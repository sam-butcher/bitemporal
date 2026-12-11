"""Reproduce a regulatory report exactly as it was filed, then restate it with what is known now.
See README.md for a walkthrough."""

import os
from datetime import datetime, timezone
from decimal import Decimal

from bitemporal import Entity, F, Fact, FactBase, FixedClock, Key, Subject


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


class Counterparty(Entity):
    lei: Key[str]
    name: str


class Exposure(Fact):
    counterparty: Subject[Counterparty]
    amount: Decimal  # EUR
    rating: str


THRESHOLD = Decimal(25_000_000)  # a large exposure, for this report
QUARTER_END = utc(2026, 3, 31, 17)  # close of business on the last day of Q1

DATABASE = os.environ.get("TYPEDB_DATABASE", "regulatory-report-demo")
clock = FixedClock(utc(2026, 1, 5, 9))  # system time; a live system would use the default SystemClock
fb = FactBase.connect(os.environ.get("TYPEDB_ADDRESS", "localhost:1729"), database=DATABASE, model=[Exposure],
                      username=os.environ.get("TYPEDB_USERNAME", "admin"),
                      password=os.environ.get("TYPEDB_PASSWORD", "password"), clock=clock)


def day(at: datetime) -> str:
    return f"{at:%b} {at.day}"


def name(counterparty) -> str:
    return fb.load(counterparty).name


def print_report(title: str, versions) -> None:
    print(f"{title}\n" + "".join(f"  {name(v.counterparty):<16}{v.amount:>14,.0f}  {v.rating}\n" for v in versions))


# --- Q1: exposures are booked as they happen ---------------------------------------------------------------

if fb.driver.databases.contains(DATABASE):
    fb.driver.databases.get(DATABASE).delete()
fb.migrate()

with fb.transaction() as tx:
    alder = tx.insert(Counterparty(lei="LEI-ALDER", name="Alder Capital"))
    birch = tx.insert(Counterparty(lei="LEI-BIRCH", name="Birch Logistics"))
    cedar = tx.insert(Counterparty(lei="LEI-CEDAR", name="Cedar Energy"))
    for counterparty, amount, rating in [(alder, 30_000_000, "A"), (birch, 18_000_000, "BBB"),
                                         (cedar, 40_000_000, "AA")]:
        tx.timeline(Exposure, counterparty=counterparty).put(
            amount=Decimal(amount), rating=rating, valid_from=tx.system_time)

clock.set(utc(2026, 2, 10, 9))
fb.timeline(Exposure, counterparty=birch).patch(amount=Decimal(27_000_000), valid_from=clock.now())

clock.set(utc(2026, 3, 15, 9))
fb.timeline(Exposure, counterparty=cedar).patch(amount=Decimal(12_000_000), valid_from=clock.now())

# --- April 10: the Q1 report is filed ----------------------------------------------------------------------

clock.set(utc(2026, 4, 10, 9))
filed_at = clock.now()
filed = fb.snapshot(valid_at=QUARTER_END).find(Exposure, where=F.amount >= THRESHOLD)
print_report(f"Large exposures at Q1 end, as filed on {day(filed_at)}:", filed)

# --- After filing: corrections arrive ------------------------------------------------------------------------

clock.set(utc(2026, 4, 20, 9))  # a trade booked late: Alder's exposure rose on March 28
fb.timeline(Exposure, counterparty=alder).patch(amount=Decimal(45_000_000), valid_from=utc(2026, 3, 28))

clock.set(utc(2026, 5, 1, 9))  # Birch is downgraded from April 15, after the quarter
fb.timeline(Exposure, counterparty=birch).patch(rating="BB", valid_from=utc(2026, 4, 15))

clock.set(utc(2026, 5, 3, 9))  # Cedar's repayment settled on April 2, not March 15
fb.timeline(Exposure, counterparty=cedar).patch(amount=Decimal(40_000_000), valid_from=utc(2026, 3, 15),
                                                valid_to=utc(2026, 4, 2))

# --- May 10: the regulator asks questions ------------------------------------------------------------------

clock.set(utc(2026, 5, 10, 9))

reproduced = fb.snapshot(valid_at=QUARTER_END, known_at=filed_at).find(Exposure, where=F.amount >= THRESHOLD)
assert [v.fact for v in reproduced] == [v.fact for v in filed]  # the same facts; some superseded since
print_report("Reproduced today, as known at filing:", reproduced)

restated = fb.snapshot(valid_at=QUARTER_END).find(Exposure, where=F.amount >= THRESHOLD)
print_report("Restated with what is known today:", restated)

print("What changed about Q1 end since filing, and when we learned it:")
for then, now in fb.diff(Exposure, valid_at=QUARTER_END, known_at=(filed_at, None)):
    learned = fb.timeline(Exposure, counterparty=now.counterparty).believed_since(valid_at=QUARTER_END)
    print(f"  {name(now.counterparty):<16}{then.amount:>14,.0f} -> {now.amount:,.0f}, recorded {day(learned)}")

fb.close()
