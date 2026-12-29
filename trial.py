"""Shared local HVT research ledger. All balances and cases are experimental."""

import argparse
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path


RULE = "additional-meal-v1"
CAP = 10
DEFAULT_REVIEW_DAYS = 30
ROLES = ("researcher", "reviewer")
VERDICTS = ("supported", "uncertain", "unsupported")
DEFAULT_LEDGER = Path(__file__).with_name("hvt-trial.sqlite3")

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    outcome TEXT PRIMARY KEY, giver TEXT NOT NULL, summary TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews (
    seq INTEGER PRIMARY KEY, reference TEXT UNIQUE NOT NULL,
    outcome TEXT NOT NULL REFERENCES cases(outcome), role TEXT NOT NULL,
    verdict TEXT NOT NULL, reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS entries (
    seq INTEGER PRIMARY KEY, reference TEXT NOT NULL UNIQUE,
    outcome TEXT UNIQUE REFERENCES cases(outcome), sender TEXT, recipient TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK (amount > 0), rule TEXT,
    research_review TEXT REFERENCES reviews(reference), independent_review TEXT REFERENCES reviews(reference),
    CHECK ((sender IS NULL AND outcome IS NOT NULL AND rule IS NOT NULL AND
            research_review IS NOT NULL AND independent_review IS NOT NULL) OR
           (sender IS NOT NULL AND sender <> recipient AND outcome IS NULL AND rule IS NULL AND
            research_review IS NULL AND independent_review IS NULL))
);
CREATE TABLE IF NOT EXISTS policy (
    id INTEGER PRIMARY KEY CHECK (id = 1), review_days INTEGER NOT NULL CHECK (review_days > 0)
);
CREATE TABLE IF NOT EXISTS allocations (
    seq INTEGER PRIMARY KEY, reference TEXT NOT NULL UNIQUE,
    outcome TEXT NOT NULL REFERENCES cases(outcome), rule TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK (amount IN (0, 1)), reason TEXT NOT NULL,
    recorded_at TEXT NOT NULL, review_days INTEGER NOT NULL CHECK (review_days > 0),
    eligible_at TEXT, review_after_seq INTEGER NOT NULL,
    CHECK ((amount = 0 AND eligible_at IS NULL) OR (amount = 1 AND eligible_at IS NOT NULL))
);
CREATE TABLE IF NOT EXISTS settlements (
    outcome TEXT PRIMARY KEY REFERENCES entries(outcome),
    allocation TEXT NOT NULL UNIQUE REFERENCES allocations(reference), settled_at TEXT NOT NULL
);
"""


def connect(path):
    db = sqlite3.connect(path, isolation_level=None, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript(SCHEMA)
    return db


def rows(db, query, params=()):
    return [dict(row) for row in db.execute(query, params)]


def balances(db):
    return {row["account"]: row["balance"] for row in db.execute("""
        SELECT account, SUM(change) AS balance FROM (
            SELECT recipient AS account, amount AS change FROM entries
            UNION ALL SELECT sender, -amount FROM entries WHERE sender IS NOT NULL
        ) GROUP BY account ORDER BY account
    """)}


def latest_reviews(db, outcome):
    result = {}
    for row in db.execute("SELECT seq, role, verdict, reference FROM reviews WHERE outcome=? ORDER BY seq", (outcome,)):
        result[row["role"]] = dict(row)
    return result


def apply(db, action, *args):
    """Serialize decisions against balances, the issuance cap, and the latest reviews."""
    if any(isinstance(value, str) and not value.strip() for value in args):
        raise ValueError("Supply a nonempty value for each field.")
    db.execute("BEGIN IMMEDIATE")
    try:
        result = action(db, *args)
        db.commit()
        return result
    except BaseException:
        db.rollback()
        raise


def propose(db, outcome, giver, summary):
    """Describe one fictional outcome and its contributor."""
    old = db.execute("SELECT giver, summary FROM cases WHERE outcome=?", (outcome,)).fetchone()
    if old and tuple(old) != (giver, summary):
        raise ValueError("That outcome already has a case. Record further evidence in a review.")
    if not old:
        db.execute("INSERT INTO cases VALUES (?, ?, ?)", (outcome, giver, summary))
    return {"case": outcome, "giver": giver}


def review(db, reference, outcome, role, verdict, reason):
    """Record new evidence or challenge an earlier assessment."""
    if role not in ROLES or verdict not in VERDICTS:
        raise ValueError("Unknown trial role or verdict.")
    if not db.execute("SELECT 1 FROM cases WHERE outcome=?", (outcome,)).fetchone():
        raise ValueError("Propose the case before reviewing it.")
    existing = db.execute("SELECT outcome, role, verdict, reason FROM reviews WHERE reference=?",
                          (reference,)).fetchone()
    details = (outcome, role, verdict, reason)
    if existing and tuple(existing) != details:
        raise ValueError("That review reference already identifies another decision.")
    if not existing:
        db.execute("INSERT INTO reviews(reference, outcome, role, verdict, reason) VALUES (?, ?, ?, ?, ?)",
                   (reference, *details))
    return {"case": outcome, "latest_reviews": latest_reviews(db, outcome)}


def now():
    return datetime.now(timezone.utc)


def review_days(db):
    row = db.execute("SELECT review_days FROM policy WHERE id=1").fetchone()
    return row[0] if row else DEFAULT_REVIEW_DAYS


def deadline(start, days):
    if type(days) is not int or days < 1:
        raise ValueError("The review window must be a positive whole number of days.")
    try:
        return start + timedelta(days=days)
    except OverflowError as exc:
        raise ValueError("The review window is too long.") from exc


def set_window(db, days):
    """Set the number of review days for future reservations."""
    deadline(now(), days)
    db.execute("INSERT OR REPLACE INTO policy(id, review_days) VALUES (1, ?)", (days,))
    return {"review_days": days}


def pool(db):
    # Only the latest revision of each unsettled case reserves capacity.
    reserved = db.execute("""
        SELECT COALESCE(SUM(amount), 0) FROM allocations a
        WHERE seq IN (SELECT MAX(seq) FROM allocations GROUP BY outcome)
        AND NOT EXISTS (SELECT 1 FROM entries e WHERE e.outcome=a.outcome)
    """).fetchone()[0]
    issued = db.execute("SELECT COALESCE(SUM(amount),0) FROM entries WHERE sender IS NULL").fetchone()[0]
    return {"reserved": reserved, "available": CAP - issued - reserved}


def latest_allocation(db, outcome):
    return db.execute("SELECT * FROM allocations WHERE outcome=? ORDER BY seq DESC LIMIT 1",
                      (outcome,)).fetchone()


def _record_allocation(db, reference, outcome, rule, amount, reason, days, cutoff):
    start = now()
    eligible_at = deadline(start, days).isoformat() if amount else None
    db.execute("""INSERT INTO allocations
                  (reference, outcome, rule, amount, reason, recorded_at, review_days,
                   eligible_at, review_after_seq) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
               (reference, outcome, rule, amount, reason, start.isoformat(), days,
                eligible_at, cutoff))
    # apply() rolls back this revision if it would overbook the pool.
    if pool(db)["available"] < 0:
        raise ValueError("This trial has reached its issuance cap, including reservations.")
    return dict(latest_allocation(db, outcome))


def reserve(db, outcome):
    """Reserve one unit. Historical settled receipts remain idempotent."""
    old = db.execute("SELECT * FROM entries WHERE outcome=?", (outcome,)).fetchone()
    if old:
        return dict(old)
    current = latest_allocation(db, outcome)
    if current:
        return dict(current)
    if not db.execute("SELECT 1 FROM cases WHERE outcome=?", (outcome,)).fetchone():
        raise ValueError("Unknown case.")
    opinions = latest_reviews(db, outcome)
    if any(role not in opinions or opinions[role]["verdict"] != "supported" for role in ROLES):
        raise ValueError("Allocation is pending. Both trial roles must support one additional meal.")
    return _record_allocation(db, "reserve:" + outcome, outcome, RULE, 1,
                              "Both trial roles supported one additional meal.", review_days(db), 0)


# Earlier clients calling mint must follow the same waiting period.
mint = reserve


def correct(db, reference, outcome, rule, amount, reason):
    """Append a model or evidence correction, keeping the previous assessment."""
    if type(amount) is not int or amount not in (0, 1):
        raise ValueError("This trial permits zero or one unit per additional meal.")
    key = "correction:" + reference
    old = db.execute("SELECT * FROM allocations WHERE reference=?", (key,)).fetchone()
    if old:
        if (old["outcome"], old["rule"], old["amount"], old["reason"]) != (outcome, rule, amount, reason):
            raise ValueError("That correction reference already identifies another decision.")
        return dict(old)
    if db.execute("SELECT 1 FROM entries WHERE outcome=?", (outcome,)).fetchone():
        raise ValueError("Already settled. Record a later challenge with review.")
    current = latest_allocation(db, outcome)
    if not current:
        raise ValueError("Reserve an allocation before correcting it.")
    cutoff = db.execute("SELECT MAX(seq) FROM reviews WHERE outcome=?", (outcome,)).fetchone()[0]
    return _record_allocation(db, key, outcome, rule, amount, reason, current["review_days"], cutoff)


def allocation_status(allocation, opinions, at):
    if not allocation["amount"]:
        return "released"
    if any(r["verdict"] != "supported" for r in opinions.values()):
        return "challenged"
    if any(role not in opinions or opinions[role]["seq"] <= allocation["review_after_seq"]
           for role in ROLES):
        return "awaiting_reviews"
    if at < datetime.fromisoformat(allocation["eligible_at"]):
        return "pending"
    return "ready"


def settle(db, outcome):
    """Issue a reserved unit once its window and both reviews clear."""
    old = db.execute("SELECT * FROM entries WHERE outcome=?", (outcome,)).fetchone()
    if old:
        return dict(old)
    allocation = latest_allocation(db, outcome)
    if not allocation:
        raise ValueError("Reserve an allocation before settlement.")
    at = now()
    opinions = latest_reviews(db, outcome)
    status = allocation_status(allocation, opinions, at)
    if status != "ready":
        raise ValueError(f"Cannot settle this allocation. Status is {status}.")
    if pool(db)["available"] < 0:
        raise ValueError("Resolve the overbooked trial cap before settlement.")
    case = db.execute("SELECT giver FROM cases WHERE outcome=?", (outcome,)).fetchone()
    reference = "mint:" + outcome
    db.execute("""INSERT INTO entries(reference, outcome, recipient, amount, rule, research_review, independent_review)
                  VALUES (?, ?, ?, 1, ?, ?, ?)""",
               (reference, outcome, case["giver"], allocation["rule"],
                opinions["researcher"]["reference"], opinions["reviewer"]["reference"]))
    db.execute("INSERT INTO settlements VALUES (?, ?, ?)", (outcome, allocation["reference"], at.isoformat()))
    return dict(db.execute("SELECT * FROM entries WHERE reference=?", (reference,)).fetchone())


def transfer(db, reference, sender, recipient, amount):
    """Transfer settled units between fictional accounts."""
    if sender == recipient or type(amount) is not int or amount <= 0:
        raise ValueError("Choose different accounts and a positive whole number of trial HVT.")
    key = "transfer:" + reference
    old = db.execute("SELECT * FROM entries WHERE reference=?", (key,)).fetchone()
    if old:
        if (old["sender"], old["recipient"], old["amount"]) != (sender, recipient, amount):
            raise ValueError("That transfer reference already identifies another transfer.")
        return dict(old)
    if amount > balances(db).get(sender, 0):
        raise ValueError("Insufficient trial HVT.")
    db.execute("INSERT INTO entries(reference, sender, recipient, amount) VALUES (?, ?, ?, ?)",
               (key, sender, recipient, amount))
    return dict(db.execute("SELECT * FROM entries WHERE reference=?", (key,)).fetchone())


def show(db):
    """Report the pool, current allocations, challenges and full history."""
    accounts = balances(db)
    at = now()
    # A later review can challenge the evidence without changing a receipt.
    reviews = rows(db, "SELECT * FROM reviews ORDER BY seq")
    entries = rows(db, "SELECT * FROM entries ORDER BY seq")
    latest = {(r["outcome"], r["role"]): r for r in reviews}
    challenged = []
    issued = set()
    for entry in entries:
        if entry["sender"] is not None:
            continue
        issued.add(entry["outcome"])
        for role in ROLES:
            current = latest[entry["outcome"], role]
            if current["verdict"] != "supported":
                challenged.append(current)
    history = rows(db, "SELECT * FROM allocations ORDER BY seq")
    current_allocations = {a["outcome"]: a for a in history if a["outcome"] not in issued}
    allocations = []
    for outcome, allocation in current_allocations.items():
        opinions = {role: latest[outcome, role] for role in ROLES if (outcome, role) in latest}
        allocations.append({**allocation, "status": allocation_status(allocation, opinions, at),
                            "challenges": [r for r in opinions.values() if r["verdict"] != "supported"]})
    return {"rule": RULE, "trial_cap": CAP, "trial_supply": sum(accounts.values()),
            "review_days": review_days(db), "pool": pool(db), "allocations": allocations,
            "allocation_history": history, "settlements": rows(db, "SELECT * FROM settlements ORDER BY rowid"),
            "balances": accounts, "cases": rows(db, "SELECT * FROM cases ORDER BY outcome"),
            "reviews": reviews, "entries": entries, "challenges": challenged}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER, help="SQLite file for this trial")
    commands = parser.add_subparsers(dest="command", required=True)
    operations = {
        "show": (show, ()),
        "propose": (propose, ("outcome", "giver", "summary")),
        "review": (review, ("reference", "outcome", "role", "verdict", "reason")),
        "set-window": (set_window, ("days",)),
        "reserve": (reserve, ("outcome",)),
        "mint": (mint, ("outcome",)),
        "correct": (correct, ("reference", "outcome", "rule", "amount", "reason")),
        "settle": (settle, ("outcome",)),
        "transfer": (transfer, ("reference", "sender", "recipient", "amount")),
    }
    for cmd, (action, fields) in operations.items():
        sub = commands.add_parser(cmd, help=action.__doc__)
        for field in fields:
            if field == "role":
                sub.add_argument(field, choices=ROLES)
            elif field == "verdict":
                sub.add_argument(field, choices=VERDICTS)
            else:
                sub.add_argument(field, type=int if field in ("amount", "days") else str)
    args = parser.parse_args()
    action, fields = operations[args.command]
    try:
        db = connect(args.ledger)
        try:
            result = apply(db, action, *(getattr(args, field) for field in fields))
        finally:
            db.close()
    except (ValueError, sqlite3.Error) as err:
        parser.exit(1, f"{err}\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
