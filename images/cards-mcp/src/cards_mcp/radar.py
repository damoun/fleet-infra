"""Which cards moved, and where to look for them. Links are only written, never opened."""

import re
from decimal import Decimal
from itertools import pairwise
from urllib.parse import quote, quote_plus, urlencode

# With this many files, a 1-day average that never changed means no sales.
ENOUGH_HISTORY = 7
MIN_SALES_DAYS = 3


def sales_days(history: list[float]) -> int:
    """Days on which the 1-day average changed. The file has no sales count."""
    return sum(a != b for a, b in pairwise(history))


def signal(price: dict) -> str | None:
    trend, avg1, avg7, avg30 = (price[k] or 0 for k in ("trend", "avg1", "avg7", "avg30"))
    if not all((trend, avg1, avg7, avg30)):
        return None
    # Outside these bounds a single odd sale is likelier than a real move.
    if not 0.5 <= avg7 / avg30 <= 1.5 or not 0.5 <= trend / avg30 <= 1.5:
        return None
    if avg7 <= 0.8 * avg30 and avg1 <= 0.85 * avg30 and trend < avg30:
        return "drop"
    if avg7 >= 1.1 * avg30 and avg1 >= avg7 and trend > avg30:
        return "rise"
    return None


def candidates(
    prices: list[dict], history: dict[int, list[float]], skip: set[int]
) -> list[tuple[str, dict, int | None]]:
    """(signal, price, sales days), most traded first, then the largest move."""
    found = []
    for price in prices:
        kind = signal(price)
        if not kind or price["product_id"] in skip:
            continue
        days = None
        seen = history.get(price["product_id"], [])
        if len(seen) >= ENOUGH_HISTORY:
            days = sales_days(seen)
            if days < MIN_SALES_DAYS:
                continue
        found.append((kind, price, days))
    found.sort(key=lambda f: (-(f[2] or 0), -abs(f[1]["avg7"] / f[1]["avg30"] - 1)))
    return found


def plain_name(product_name: str) -> str:
    """Cardmarket adds the attacks: "Weedle [Multiply]"."""
    return re.sub(r"\s*\[.*", "", product_name)


def links(name: str, number: str | None, maximum: Decimal, french: str | None = None) -> dict:
    euros = int(maximum)
    query = f"{name} {number or ''}".strip()
    query_fr = f"{french or name} {number or ''}".strip()
    return {
        "vinted": "https://www.vinted.nl/catalog?"
        + urlencode({"search_text": query, "price_to": euros, "order": "newest_first"}),
        "marktplaats": f"https://www.marktplaats.nl/q/{quote_plus(query)}/"
        f"#PriceCentsTo:{euros * 100}|sortBy:SORT_INDEX|sortOrder:DECREASING",
        "leboncoin": "https://www.leboncoin.fr/recherche?"
        + urlencode({"text": query_fr, "price": f"min-{euros}", "sort": "time"}, quote_via=quote),
        "ebay": "https://www.ebay.nl/sch/i.html?"
        + urlencode({"_nkw": query, "_udhi": euros, "_sop": 10}),
    }


def cardmarket_link(product_id: int) -> str:
    return f"https://www.cardmarket.com/en/Pokemon/Products?idProduct={product_id}"
