"""Last month's Mollie payments, refunds and chargebacks. Mollie's fees are not
here: they need a token for the whole organisation."""

from datetime import datetime, timedelta
from decimal import Decimal

import jobkit


def settled(item):
    """The amount in the account's currency, whatever the customer paid in."""
    return item.get("settlementAmount") or item["amount"]


def main():
    month = (jobkit.now().replace(day=1) - timedelta(days=1)).strftime("%Y-%m")

    def rows(kind, stamp):
        """The month's items by ID: a list can repeat one across pages."""
        return {
            item["id"]: item
            for item in jobkit.mollie(f"/v2/{kind}", kind)
            if item.get(stamp)
            and datetime.fromisoformat(item[stamp]).astimezone(jobkit.TZ).strftime("%Y-%m") == month
        }.values()

    refunds = rows("refunds", "createdAt")
    chargebacks = rows("chargebacks", "createdAt")
    table = (
        ("Payments", 1, rows("payments", "paidAt")),
        ("Refunds", -1, [r for r in refunds if r["status"] not in ("failed", "canceled")]),
        ("Chargebacks", -1, [c for c in chargebacks if not c.get("reversedAt")]),
    )
    currencies = {settled(item)["currency"] for _, _, items in table for item in items}
    if len(currencies) > 1:
        raise SystemExit(f"mixed currencies: {sorted(currencies)}")

    print(f"Mollie {month} ({next(iter(currencies), 'EUR')})\n")
    print("| | Count | Amount |\n|---|---|---|")
    net = Decimal(0)
    for name, sign, items in table:
        amount = sum((sign * abs(Decimal(settled(i)["value"])) for i in items), Decimal(0))
        net += amount
        print(f"| {name} | {len(items)} | {amount:.2f} |")
    print(f"| Net | | {net:.2f} |")
    print("\nBefore Mollie's fees. PayPal payments are not in these figures.")


if __name__ == "__main__":
    main()
