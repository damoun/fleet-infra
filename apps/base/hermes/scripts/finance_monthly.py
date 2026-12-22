"""Last month's Mollie totals, fees and refunds, from the balance transactions.
Takes a month (YYYY-MM) when run by hand."""

import sys
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal

import jobkit

ROWS = {
    "payment": "Payments",
    "capture": "Payments",
    "refund": "Refunds",
    "returned-refund": "Refunds",
    "chargeback": "Chargebacks",
    "chargeback-reversal": "Chargebacks",
}


def money(amount):
    return Decimal(amount["value"]) if amount else Decimal(0)


def main():
    if len(sys.argv) > 1:
        month = sys.argv[1]
    else:
        month = (jobkit.now().replace(day=1) - timedelta(days=1)).strftime("%Y-%m")

    totals = {name: [0, Decimal(0)] for name in dict.fromkeys(ROWS.values())}
    fees = Decimal(0)
    other = defaultdict(Decimal)
    currencies, seen = set(), set()
    # The list has no date filter and no documented order, so read all of it.
    for item in jobkit.mollie("/v2/balances/primary/transactions", "balance_transactions"):
        created = datetime.fromisoformat(item["createdAt"]).astimezone(jobkit.TZ)
        if item["id"] in seen or created.strftime("%Y-%m") != month:
            continue
        seen.add(item["id"])
        currencies.add(item["resultAmount"]["currency"])
        if item["type"].endswith("-fee"):
            fees += money(item["resultAmount"])
            continue
        fees += money(item.get("deductions"))
        if item["type"] in ROWS:
            row = totals[ROWS[item["type"]]]
            row[0] += 1
            row[1] += money(item["initialAmount"])
        else:
            other[item["type"]] += money(item["resultAmount"])
    if len(currencies) > 1:
        raise SystemExit(f"mixed currencies on one balance: {sorted(currencies)}")

    print(f"Mollie {month} ({next(iter(currencies), 'EUR')})\n")
    print("| | Count | Amount |\n|---|---|---|")
    for name, (count, amount) in totals.items():
        print(f"| {name} | {count} | {amount:.2f} |")
    print(f"| Fees | | {fees:.2f} |")
    print(f"| Net | | {sum(row[1] for row in totals.values()) + fees:.2f} |")
    if other:
        print("\nOther balance movements:")
        for kind, amount in sorted(other.items()):
            print(f"- {jobkit.clean(kind)}: {amount:.2f}")


if __name__ == "__main__":
    main()
