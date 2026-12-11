"""An auditable log of an agent's decisions: what it decided, why, and what it knew when it did.
See README.md for a walkthrough."""

import os
from datetime import datetime, timezone
from decimal import Decimal

from bitemporal import Entity, Fact, FactBase, FixedClock, Key, Role, Subject


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


class Customer(Entity):
    customer_id: Key[str]
    name: str


class Agent(Entity):
    agent_id: Key[str]


class Reviewer(Entity):
    reviewer_id: Key[str]


class RiskScore(Fact):
    customer: Subject[Customer]
    score: int


class CreditLimit(Fact):
    customer: Subject[Customer]
    limit: Decimal
    decided_by: Role[Agent | Reviewer]
    rationale: str


def policy(score: int) -> Decimal:
    return Decimal(50_000) if score >= 700 else Decimal(10_000)


DATABASE = "agent-decisions-demo"
clock = FixedClock(utc(2026, 6, 1, 9))  # system time; a live system would use the default SystemClock
fb = FactBase.connect(os.environ.get("TYPEDB_ADDRESS", "localhost:1729"), database=DATABASE,
                      model=[RiskScore, CreditLimit], username=os.environ.get("TYPEDB_USERNAME", "admin"),
                      password=os.environ.get("TYPEDB_PASSWORD", "password"), clock=clock)


def when(at: datetime | None) -> str:
    return "-" if at is None else f"{at:%b} {at.day} {at:%H:%M}"


def name(customer) -> str:
    return fb.load(customer).name


# --- June 1: customers and their risk scores arrive from a credit bureau -----------------------------------

if fb.driver.databases.contains(DATABASE):
    fb.driver.databases.get(DATABASE).delete()
fb.migrate()

with fb.transaction() as tx:
    harbor = tx.insert(Customer(customer_id="C-1", name="Harbor Bakery"))
    quill = tx.insert(Customer(customer_id="C-2", name="Quill Studio"))
    agent = tx.insert(Agent(agent_id="credit-agent-v3"))
    reviewer = tx.insert(Reviewer(reviewer_id="r.okafor"))
    tx.timeline(RiskScore, customer=harbor).put(score=720, valid_from=tx.system_time)
    tx.timeline(RiskScore, customer=quill).put(score=640, valid_from=tx.system_time)

# --- June 2: the agent sets each customer's credit limit -----------------------------------------------------


def agent_decides(customer) -> None:
    now = clock.now()
    score = fb.get(RiskScore, customer=customer, valid_at=now).score
    fb.timeline(CreditLimit, customer=customer).put(
        limit=policy(score), decided_by=agent, rationale=f"risk score {score}", valid_from=now)


clock.set(utc(2026, 6, 2, 10))
agent_decides(harbor)
agent_decides(quill)

# --- June 9: the bureau corrects Harbor's score, back to June 1 ----------------------------------------------

clock.set(utc(2026, 6, 9, 14))
fb.timeline(RiskScore, customer=harbor).put(score=610, valid_from=utc(2026, 6, 1, 9))

# --- June 10: a reviewer audits the agent's decisions ------------------------------------------------------

clock.set(utc(2026, 6, 10, 11))
print("Agent decisions, checked against the inputs as known then and as known now:")
for limits in fb.timelines(CreditLimit):
    for decision in limits.audit():
        if decision.decided_by.type is not Agent or decision.system.start != decision.valid.start:
            continue  # only the agent's original decisions, not re-recorded copies
        scores = fb.timeline(RiskScore, customer=decision.customer)
        then = scores.get(valid_at=decision.valid.start, known_at=decision.system.start).score
        now = scores.get(valid_at=decision.valid.start).score
        verdict = "ok" if policy(now) == decision.limit else f"policy now gives {policy(now):,.0f}"
        print(f"  {name(decision.customer):<14}{decision.limit:>8,.0f}  "
              f"score then {then}, now {now}: {verdict}")

fb.timeline(CreditLimit, customer=harbor).put(
    limit=Decimal(10_000), decided_by=reviewer, rationale="bureau corrected the risk score to 610",
    valid_from=clock.now())

# --- The log --------------------------------------------------------------------------------------------------

print("\nHarbor Bakery's credit limit, every version ever recorded:")
print(f"  {'limit':>8}  {'valid from':<13}{'valid to':<13}{'recorded':<13}{'superseded':<13}decided by")
for version in fb.timeline(CreditLimit, customer=harbor).audit():
    print(f"  {version.limit:>8,.0f}  {when(version.valid.start):<13}{when(version.valid.end):<13}"
          f"{when(version.system.start):<13}{when(version.system.end):<13}"
          f"{version.decided_by.key}: {version.rationale}")

on_june_5 = fb.get(CreditLimit, customer=harbor, valid_at=utc(2026, 6, 5)).limit
print(f"\nHarbor Bakery's limit on June 5, as known today: {on_june_5:,.0f}")

fb.close()
