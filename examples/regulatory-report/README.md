# A regulatory report as of a past date

A bank files a quarterly report of its large exposures: counterparties it's owed at least €25m by at the
end of the quarter. After filing, corrections arrive. The regulator then asks two questions: what exactly
did you file, and what should you have filed? Answering both needs every past belief kept, not just the
latest one.

Run it against a TypeDB 3.15 server:

```sh
pip install -e .    # from the repository root
TYPEDB_ADDRESS=localhost:1729 python examples/regulatory-report/report.py
```

`TYPEDB_USERNAME`, `TYPEDB_PASSWORD` and `TYPEDB_DATABASE` default to `admin`, `password` and
`regulatory-report-demo`. The script recreates the database on each run, and leaves it there to explore.

## The model

```python
class Counterparty(Entity):
    lei: Key[str]
    name: str


class Exposure(Fact):
    counterparty: Subject[Counterparty]
    amount: Decimal  # EUR
    rating: str
```

Each counterparty has one exposure timeline. The demo sets the clock by hand, with a `FixedClock`, so that
each write has the system time of the day it happened.

## Q1, and the filing

Exposures are booked through the quarter: Alder at €30m, Birch rising to €27m in February, and Cedar
repaid down to €12m in March. On April 10 the report is filed. It reads the exposures that held at the
quarter's close, as known at the time of filing:

```python
filed_at = clock.now()
filed = fb.snapshot(valid_at=QUARTER_END).find(Exposure, where=F.amount >= THRESHOLD)
```

```text
Large exposures at Q1 end, as filed on Apr 10:
  Alder Capital       30,000,000  A
  Birch Logistics     27,000,000  BBB
```

## Corrections after filing

Three things are recorded after the filing. Two of them change what was true during the quarter:

```python
clock.set(utc(2026, 4, 20, 9))  # a trade booked late: Alder's exposure rose on March 28
fb.timeline(Exposure, counterparty=alder).patch(amount=Decimal(45_000_000), valid_from=utc(2026, 3, 28))

clock.set(utc(2026, 5, 1, 9))  # Birch is downgraded from April 15, after the quarter
fb.timeline(Exposure, counterparty=birch).patch(rating="BB", valid_from=utc(2026, 4, 15))

clock.set(utc(2026, 5, 3, 9))  # Cedar's repayment settled on April 2, not March 15
fb.timeline(Exposure, counterparty=cedar).patch(amount=Decimal(40_000_000), valid_from=utc(2026, 3, 15),
                                                valid_to=utc(2026, 4, 2))
```

Each correction is a write with a past `valid_from`. It supersedes what was believed before, but doesn't
delete it.

## What was filed

A snapshot with `known_at=filed_at` ignores everything recorded after the filing, so it reproduces the
report exactly:

```python
reproduced = fb.snapshot(valid_at=QUARTER_END, known_at=filed_at).find(Exposure, where=F.amount >= THRESHOLD)
```

```text
Reproduced today, as known at filing:
  Alder Capital       30,000,000  A
  Birch Logistics     27,000,000  BBB
```

## What should have been filed

Without `known_at`, the same query reads what is believed now. Alder's late trade raises its exposure, and
Cedar now counts as a large exposure because its repayment came after the quarter's close. Birch's
downgrade doesn't appear, because it took effect after the quarter:

```python
restated = fb.snapshot(valid_at=QUARTER_END).find(Exposure, where=F.amount >= THRESHOLD)
```

```text
Restated with what is known today:
  Alder Capital       45,000,000  A
  Birch Logistics     27,000,000  BBB
  Cedar Energy        40,000,000  AA
```

## What changed, and when

`diff` compares the two beliefs about the quarter's close, and returns each exposure that differs.
`believed_since` says when today's belief about the quarter's close was first recorded: the day of the
correction.

```python
for then, now in fb.diff(Exposure, valid_at=QUARTER_END, known_at=(filed_at, None)):
    learned = fb.timeline(Exposure, counterparty=now.counterparty).believed_since(valid_at=QUARTER_END)
    print(f"  {name(now.counterparty):<16}{then.amount:>14,.0f} -> {now.amount:,.0f}, recorded {day(learned)}")
```

```text
What changed about Q1 end since filing, and when we learned it:
  Alder Capital       30,000,000 -> 45,000,000, recorded Apr 20
  Cedar Energy        12,000,000 -> 40,000,000, recorded May 3
```
