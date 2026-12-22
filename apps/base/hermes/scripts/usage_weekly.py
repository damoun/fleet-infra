"""Tokens and cost per bot since the last report, read from each profile's
state.db. No model. Silent when nothing was used."""

import sqlite3
from contextlib import closing
from datetime import timedelta
from decimal import Decimal

import jobkit

TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
KEY = ("session_id", "model", "billing_provider", "billing_base_url", "billing_mode", "task")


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
        return db.execute("SELECT * FROM session_model_usage").fetchall()


def main():
    now = jobkit.now()
    state = jobkit.load_state("usage")
    if state and jobkit.previous_run_failed(__file__):
        state = state["before"]
    seen = state["rows"] if state else {}
    week_ago = now - timedelta(days=7)
    since = state["at"] if state else week_ago.isoformat()

    snapshot, table = {}, []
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
            elif state or (row["first_seen"] or 0) >= week_ago.timestamp():
                old = [0] * len(TOKENS) + [0]
            else:
                continue  # first report: older sessions only set the baseline
            delta = [max(new - was, 0) for new, was in zip(counts, old)]
            if not any(delta):
                continue
            tokens = [a + b for a, b in zip(tokens, delta)]
            cost += Decimal(str(amount)) - Decimal(str(old[-1]))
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
    print(end="", flush=True)
    before = {"at": since, "rows": seen} if state else None
    jobkit.save_state("usage", {"at": now.isoformat(), "rows": snapshot, "before": before})


if __name__ == "__main__":
    main()
