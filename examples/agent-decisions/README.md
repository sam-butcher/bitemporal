# An auditable log of agent decisions

An agent sets credit limits for small-business customers, from risk scores supplied by a credit bureau.
A week later, the bureau corrects one of the scores. A reviewer then needs to know, for each decision, what
the agent knew when it made it. That shows whether the agent followed its policy, and which decisions
the correction affects. The library keeps every past belief, so both the decisions and their inputs can be
read as they stood at any moment.

Run it against a TypeDB 3.15 server:

```sh
pip install -e .    # from the repository root
TYPEDB_ADDRESS=localhost:1729 python examples/agent-decisions/decisions.py
```

`TYPEDB_USERNAME` and `TYPEDB_PASSWORD` default to `admin` and `password`. The script recreates the
`agent-decisions-demo` database on each run, and leaves it there to explore.

## The model

```python
class RiskScore(Fact):
    customer: Subject[Customer]
    score: int


class CreditLimit(Fact):
    customer: Subject[Customer]
    limit: Decimal
    decided_by: Role[Agent | Reviewer]
    rationale: str
```

A decision is a version of a customer's `CreditLimit`. It records who made it and why. Its valid time is
when the limit is in force, and its system time is when the decision was recorded. The demo sets the clock
by hand, with a `FixedClock`, so that each write has the system time of the moment it happened.

## The agent decides

On June 1 the bureau scores Harbor Bakery at 720 and Quill Studio at 640. On June 2 the agent reads each
score and applies its policy: a limit of 50,000 for a score of 700 or more, and 10,000 otherwise.

```python
def agent_decides(customer) -> None:
    now = clock.now()
    score = fb.get(RiskScore, customer=customer, valid_at=now).score
    fb.timeline(CreditLimit, customer=customer).put(
        limit=policy(score), decided_by=agent, rationale=f"risk score {score}", valid_from=now)
```

## The input is corrected

On June 9 the bureau reports that Harbor's score was wrong: it has been 610 since June 1. The correction is
written with a past `valid_from`, so the record now says the score was 610 on June 2, while still keeping
the 720 that was believed then:

```python
fb.timeline(RiskScore, customer=harbor).put(score=610, valid_from=utc(2026, 6, 1, 9))
```

## The review

For each of the agent's decisions, the reviewer reads the score the decision was based on twice: as known
when the decision was recorded, and as known now. `known_at` is the only difference:

```python
then = scores.get(valid_at=decision.valid.start, known_at=decision.system.start).score
now = scores.get(valid_at=decision.valid.start).score
```

```text
Agent decisions, checked against the inputs as known then and as known now:
  Harbor Bakery   50,000  score then 720, now 610: policy now gives 10,000
  Quill Studio    10,000  score then 640, now 640: ok
```

The agent followed its policy on what it knew. Harbor's limit needs changing because of the corrected
input, so the reviewer lowers it from now on, with their own rationale:

```python
fb.timeline(CreditLimit, customer=harbor).put(
    limit=Decimal(10_000), decided_by=reviewer, rationale="bureau corrected the risk score to 610",
    valid_from=clock.now())
```

The override isn't backdated. The 50,000 limit really was in force from June 2 to June 10, and the record
should say so.

## The log

`audit()` returns every version ever recorded, superseded ones included:

```text
Harbor Bakery's credit limit, every version ever recorded:
     limit  valid from   valid to     recorded     superseded   decided by
    50,000  Jun 2 10:00  -            Jun 2 10:00  Jun 10 11:00 credit-agent-v3: risk score 720
    50,000  Jun 2 10:00  Jun 10 11:00 Jun 10 11:00 -            credit-agent-v3: risk score 720
    10,000  Jun 10 11:00 -            Jun 10 11:00 -            r.okafor: bureau corrected the risk score to 610
```

- The first row is the agent's decision as recorded on June 2: open-ended, and superseded by the review.
- The second is the same decision, re-recorded by the review with its end date. The review closes the open-
  ended version and records what's still true of it, so the agent's decision and rationale stay in the
  current record.
- The third is the reviewer's decision.

Nothing is deleted or edited in place, so the log can't lose a decision. Reading the limit at a past date
still gives the limit that was in force then:

```text
Harbor Bakery's limit on June 5, as known today: 50,000
```
