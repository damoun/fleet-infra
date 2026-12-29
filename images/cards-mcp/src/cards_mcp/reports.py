"""Quarter figures and price changes from the ledger."""

import csv
import io
import re
from datetime import date
from decimal import Decimal

from . import deals
from .models import Item, Settings

MARGIN = ("private", "margin_dealer")
COLUMNS = (
    "id", "name", "set", "number", "condition", "language", "grade", "seller_type",
    "purchase_date", "purchase_platform", "purchase_ref", "price", "extra_costs", "input_btw",
    "sale_date", "sale_platform", "sale_ref", "sale_price", "shipping_received", "shipping_paid",
    "fee", "packaging", "btw", "profit",
)  # fmt: skip


def quarter_of(day: date) -> str:
    return f"{day.year}-Q{(day.month + 2) // 3}"


def row(item: Item) -> list:
    sale = item.sale
    sold = [None] * 10
    if sale:
        sold = [
            sale.date, sale.platform, sale.order_ref, sale.price, sale.shipping_received,
            sale.shipping_paid, sale.fee, sale.packaging, deals.item_vat(item),
            deals.item_profit(item),
        ]  # fmt: skip
    return [
        item.id, item.name, item.set_name, item.number, item.condition, item.language, item.grade,
        item.seller_type, item.purchase_date, item.purchase_platform, item.purchase_ref,
        item.price, item.extra_costs, item.input_btw, *sold,
    ]  # fmt: skip


def quarter(items: list[Item], name: str) -> dict:
    if not re.fullmatch(r"\d{4}-Q[1-4]", name):
        raise ValueError(f"not a quarter: {name} (use 2027-Q1)")
    items = [i for i in items if not i.void]
    bought = [i for i in items if quarter_of(i.purchase_date) == name]
    sold = [i for i in items if i.sale and quarter_of(i.sale.date) == name]

    def turnover(group: list[Item]) -> Decimal:
        return sum((i.sale.price + i.sale.shipping_received for i in group), deals.ZERO)

    def total(values) -> Decimal:
        return sum(values, deals.ZERO)

    margin_sold = [i for i in sold if i.seller_type in MARGIN]
    margin_bought = [i for i in bought if i.seller_type in MARGIN]
    normal_sold = [i for i in sold if i.seller_type == "btw_dealer"]
    private_sold = [i for i in sold if i.seller_type == "own_collection"]
    global_margin = turnover(margin_sold) - total(i.price for i in margin_bought)

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(COLUMNS)
    writer.writerows(row(i) for i in items if i in bought or i in sold)
    return {
        "quarter": name,
        "bought": len(bought),
        "sold": len(sold),
        "profit": total(deals.item_profit(i) for i in sold if i.seller_type != "own_collection"),
        "margin_scheme": {
            "sales": turnover(margin_sold),
            "purchases_this_quarter": total(i.price for i in margin_bought),
            "individual_method_btw": total(deals.item_vat(i) for i in margin_sold),
            # A negative margin gives no BTW now; it carries over to later periods.
            "globalisation_method_margin": global_margin,
            "globalisation_method_btw": deals.vat_in(max(deals.ZERO, global_margin)),
        },
        "normal_scheme": {
            "sales": turnover(normal_sold),
            "btw": total(deals.item_vat(i) for i in normal_sold),
            "input_btw_this_quarter": total(i.input_btw for i in bought),
        },
        "own_collection_sales": turnover(private_sold),
        "csv": out.getvalue(),
    }


def reprice(items: list[Item], prices: dict[int, dict], s: Settings) -> list[dict]:
    """Listed cards whose price is off by more than 10% and 1 euro."""
    result = []
    for item in items:
        price = prices.get(item.product_id)
        if item.void or item.sale or not item.listed_on or not price:
            continue
        # The price file knows nothing of graded cards.
        reference = None if item.grade else deals.reference(price, item.reverse)
        if reference is None:
            continue
        target = deals.sale_price(reference, item.condition, item.language, item.listed_on, s)
        change = target - item.listed_price
        single = target >= s.min_single_price
        if single and (abs(change) <= 1 or abs(change) * 10 <= item.listed_price):
            continue
        result.append({
            "id": item.id,
            "name": item.name,
            "number": item.number,
            "platform": item.listed_on,
            "listed": item.listed_price,
            "advice": target if single else "sell in a lot",
            "market": reference,
            "days_listed": (date.today() - item.listed_date).days if item.listed_date else None,
        })  # fmt: skip
    return result
