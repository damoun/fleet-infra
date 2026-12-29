"""Tokens and cost per bot since the last monthly report, and the biggest uses,
read from each profile's state.db. A second run in the same month reports the
month so far and leaves the baseline alone."""

import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import timedelta
from decimal import Decimal

import jobkit

TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
KEY = ("session_id", "model", "billing_provider", "billing_base_url", "billing_mode", "task")
TOP = 15


def profiles():
    root = jobkit.HOME.parent.parent if jobkit.HOME.parent.name == "profiles" else jobkit.HOME
    homes = [("default", root)] + [(p.name, p) for p in sorted((root / "profiles").glob("*"))]
    found = [(name, home / "state.db") for name, home in homes if (home / "state.db").exists()]
    if not found:
        raise SystemExit(f"no state.db under {root}")
    return found


def usage_rows(database):
    with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        return db.execute(
            "SELECT u.*, s.source, s.title FROM session_model_usage u"
            " LEFT JOIN sessions s ON s.id = u.session_id"
        ).fetchall()


def use(row):
    """What the tokens went to. Chat titles stay out: they can be private."""
    if row["source"] != "cron":
        name = "chat"
    else:
        # Hermes titles these sessions "<job name> · <date>".
        name = f"job {jobkit.clean((row['title'] or 'without a name').split(' · ')[0])}"
    return f"{name}, {row['task']}" if row["task"] else name


def main():
    now = jobkit.now()
    state = jobkit.load_state("usage")
    if state and jobkit.previous_run_failed(__file__):
        state = state["before"]
    seen = state["rows"] if state else {}
    month_ago = now - timedelta(days=31)
    since = state["at"] if state else month_ago.isoformat()

    snapshot, table = {}, []
    uses = defaultdict(lambda: [set(), 0, 0, Decimal(0)])
    for bot, database in profiles():
        tokens = [0] * len(TOKENS)
        cost = Decimal(0)
        unpriced = included = False
        for row in usage_rows(database):
            key = "|".join([bot] + [str(row[column]) for column in KEY])
            amount = row["actual_cost_usd"] or row["estimated_cost_usd"] or 0
            counts = [row[column] or 0 for column in TOKENS]
            snapshot[key] = counts + [str(amount)]
            if key in seen:
                old = seen[key]
            elif state or (row["first_seen"] or 0) >= month_ago.timestamp():
                old = [0] * (len(TOKENS) + 1)
            else:
                continue  # first report: older sessions only set the baseline
            delta = [max(new - was, 0) for new, was in zip(counts, old)]
            if not any(delta):
                continue
            tokens = [a + b for a, b in zip(tokens, delta)]
            spent = Decimal(str(amount)) - Decimal(str(old[-1]))
            cost += spent
            total = uses[bot, use(row), row["model"]]
            total[0].add(row["session_id"])
            total[1] += sum(delta) - delta[1]
            total[2] += delta[1]
            total[3] += spent
            if row["cost_status"] == "included":
                included = True
            elif not amount:
                unpriced = True
        if any(tokens):
            notes = [n for n, on in (("plus subscription", included), ("some unpriced", unpriced)) if on]
            table.append((bot, tokens, cost, ", ".join(notes)))

    if table:
        print(f"Usage per bot since {since[:10]}\n")
        print("| Bot | Input | Output | Cache read | Cache write | Cost USD |")
        print("|---|---|---|---|---|---|")
        for bot, tokens, cost, notes in table:
            counts = " | ".join(f"{n:,}" for n in tokens)
            print(f"| {bot} | {counts} | {cost:.2f}{f' ({notes})' if notes else ''} |")
        print(f"\nTotal: {sum(row[2] for row in table):.2f} USD (Hermes estimate)")
        print(f"\nBiggest uses, top {TOP} by tokens. Input includes the cache.\n")
        print("| Bot | Use | Model | Sessions | Input | Output | Cost USD |")
        print("|---|---|---|---|---|---|---|")
        for (bot, name, model), (sessions, read, written, spent) in sorted(
            uses.items(), key=lambda item: -(item[1][1] + item[1][2])
        )[:TOP]:
            print(f"| {bot} | {name} | {model} | {len(sessions):,} | {read:,} | {written:,} | {spent:.2f} |")
    if state and state["at"][:7] == now.isoformat()[:7]:
        return
    before = {"at": since, "rows": seen} if state else None
    jobkit.save_state("usage", {"at": now.isoformat(), "rows": snapshot, "before": before})


if __name__ == "__main__":
    main()
