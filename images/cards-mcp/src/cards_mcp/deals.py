"""Prices to profit. Pure functions, euros as Decimal."""

from collections.abc import Callable
from decimal import ROUND_HALF_UP, Decimal

from .models import Item, Platform, SellerType, Settings

CENT = Decimal("0.01")
ZERO = Decimal(0)
RATE = Decimal(21)


def cents(amount: Decimal) -> Decimal:
    return amount.quantize(CENT, ROUND_HALF_UP)


def vat_in(gross: Decimal) -> Decimal:
    return cents(gross * RATE / (100 + RATE))


def reference(price: dict, reverse: bool = False) -> Decimal | None:
    """The lowest of trend, 7-day and 30-day average: one odd sale moves each of them.

    The file's "low" is left out on purpose. It is the cheapest offer in any condition.
    """
    suffix = "_holo" if reverse else ""
    values = [price.get(k + suffix) for k in ("trend", "avg7", "avg30")]
    # The file uses 0 as well as null for "no sales".
    known = [Decimal(str(v)) for v in values if v]
    return min(known) if known else None


def sale_price(
    ref: Decimal, condition: str, language: str, platform: Platform, s: Settings
) -> Decimal:
    language_factor = s.language_factors.get(language, s.other_language_factor)
    platform_factor = s.vinted_factor if platform == "vinted" else s.cardmarket_factor
    return cents(ref * s.condition_factors[condition] * language_factor * platform_factor)


def best_sale(
    ref: Decimal, condition: str, language: str, s: Settings, platform: Platform | None = None
) -> tuple[Decimal, Platform]:
    """Cardmarket from 25 euros, where shipping is tracked anyway; Vinted below."""
    if platform is None:
        on_cardmarket = sale_price(ref, condition, language, "cardmarket", s)
        platform = "cardmarket" if on_cardmarket >= 25 else "vinted"
    return sale_price(ref, condition, language, platform, s), platform


def fee(price: Decimal, platform: Platform, s: Settings) -> Decimal:
    pct = s.vinted_fee_pct if platform == "vinted" else s.cardmarket_fee_pct
    return cents(price * pct / 100)


def vat(turnover: Decimal, price: Decimal, seller: SellerType) -> Decimal:
    """BTW due on a sale: on the margin, or on the full price for goods bought with BTW.

    Purchase postage and platform fees do not lower the margin here, which is the
    cautious reading. A loss gives no BTW back on a single item.
    """
    if seller == "own_collection":
        return ZERO
    if seller == "btw_dealer":
        return vat_in(turnover)
    return vat_in(max(ZERO, turnover - price))


def selling_costs(price: Decimal, platform: Platform, s: Settings) -> Decimal:
    return fee(price, platform, s) + s.packaging + cents(s.trip_cost / s.parcels_per_trip)


def highest_price(accepts: Callable[[Decimal], bool], ceiling: Decimal) -> Decimal | None:
    """The highest price in cents that is still accepted; dearer is never better."""
    if not accepts(ZERO):
        return None
    low, high = 0, int(ceiling / CENT)
    while low < high:
        middle = (low + high + 1) // 2
        if accepts(middle * CENT):
            low = middle
        else:
            high = middle - 1
    return low * CENT


def evaluate(
    sales: list[tuple[Decimal, Platform]],
    price: Decimal | None,
    extra_costs: Decimal,
    seller: SellerType,
    s: Settings,
    ignored: Decimal = ZERO,
) -> dict:
    """Verdict on buying cards that would sell at `sales`, each in its own parcel.

    `ignored` is the value of the cards in the lot that are too cheap to sell alone. They take
    their share of the lot price, as in the ledger, which leaves more margin on the others.
    """
    revenue = sum((p for p, _ in sales), ZERO)
    costs = sum((selling_costs(p, platform, s) for p, platform in sales), ZERO)

    def btw(buy: Decimal) -> Decimal:
        share = buy * revenue / (revenue + ignored) if revenue else ZERO
        return vat(revenue, share, seller)

    def profit(buy: Decimal) -> Decimal:
        return revenue - costs - extra_costs - buy - btw(buy)

    def accepts(buy: Decimal) -> bool:
        minimum = max(s.min_profit, (buy + extra_costs) * s.min_return_pct / 100)
        return profit(buy) >= minimum

    maximum = highest_price(accepts, revenue)
    result = {
        "expected_sale": revenue,
        "selling_costs": costs,
        "max_buy_price": maximum,
        "verdict": "pass" if maximum is None else "ask_price",
    }
    if price is not None:
        result |= {
            "verdict": "buy" if accepts(price) else "pass",
            "btw": btw(price),
            "profit": profit(price),
        }
    return result


def item_vat(item: Item) -> Decimal:
    return vat(item.sale.price + item.sale.shipping_received, item.price, item.seller_type)


def item_profit(item: Item) -> Decimal:
    sale = item.sale
    income = sale.price + sale.shipping_received + item.input_btw
    costs = item.price + item.extra_costs + sale.shipping_paid + sale.fee + sale.packaging
    return income - costs - item_vat(item)


def allocate(total: Decimal, weights: list[Decimal]) -> list[Decimal]:
    """Split a lot price over its cards, exact to the cent."""
    if not any(weights):
        weights = [Decimal(1)] * len(weights)
    whole, shares, given, seen = sum(weights), [], ZERO, ZERO
    for weight in weights:
        seen += weight
        share = cents(total * seen / whole) - given
        given += share
        shares.append(share)
    return shares
