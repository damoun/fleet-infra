"""MCP server: card prices, deal verdicts and the ledger of a card resale business."""

import logging
import os
import threading
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

import httpx
from mcp.server.fastmcp import FastMCP
from pydantic import Field
from pydantic_core import to_json
from starlette.requests import Request
from starlette.responses import PlainTextResponse

from . import deals, radar, reports, sources
from .models import (
    BoughtCard,
    Condition,
    Item,
    Language,
    LotCard,
    Money,
    Platform,
    Sale,
    SellerType,
    Settings,
)
from .store import Store

# A card stays out of the radar for this long after it was sent.
QUIET_DAYS = 14
# TCGdex cannot name every product; ask again after this long.
UNKNOWN_DAYS = 30
# Names looked up per radar run. The answers are cached, so later runs go further.
MAX_LOOKUPS = 25
# From this amount per seller, a purchase needs a signed purchase statement.
STATEMENT_FROM = Decimal(500)

CLOSED_QUARTER = (
    "This changes the figures of an earlier quarter: check if its BTW return must be corrected."
)

store = Store(Path(os.environ.get("DATA_DIR", "/data")) / "cards.db")
tcgdex = sources.Tcgdex(store, httpx.AsyncClient(timeout=30))

mcp = FastMCP(
    "cards",
    instructions=(
        "Prices, deal verdicts and ledger for buying and reselling trading cards, in euros. "
        "find_card gives the product_id that the other tools need. All amounts come from these "
        "tools: never calculate or estimate one yourself. Prices are Cardmarket averages over "
        "all conditions and languages, adjusted by estimated factors in get_settings. "
        "Never store names, addresses or other personal details of buyers and sellers."
    ),
    host="0.0.0.0",
    port=8000,
    stateless_http=True,
)


def text(value: Any) -> str:
    return to_json(value).decode()


def priced(product_id: int) -> dict:
    price = store.price(product_id)
    if not store.meta("prices_created"):
        raise ValueError("the price file is not loaded yet; try again in a minute")
    if not price:
        raise ValueError(f"no price for product {product_id}; use a product_id from find_card")
    return price


def market_value(card: BoughtCard, s: Settings) -> Decimal | None:
    reference = deals.reference(store.price(card.product_id) or {}, card.reverse)
    if reference is None:
        return None
    return deals.sale_price(reference, card.condition, card.language, "cardmarket", s)


def prices_date() -> str:
    return (store.meta("prices_created") or "no price file loaded yet")[:10]


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(_: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


@mcp.tool(structured_output=False)
async def find_card(name: str, language: Language, number: str | None = None) -> str:
    """Find a card's product_id.

    name is as printed, in the card's language. number is the collector number as printed, with
    the set total when readable: "4/102" is much more precise than "4". A card can have several
    products (first edition, shadowless, stamped): compare the variants with the photo.
    incomplete means there were more matches than shown: ask for the number.
    """
    cards, incomplete = await tcgdex.find(name, number, language)
    found = [
        {
            "name": card["name"],
            "number": card["localId"],
            "set": card["set"]["name"],
            "rarity": card.get("rarity"),
            "image": f"{card['image']}/high.webp" if card.get("image") else None,
            "products": [
                {"product_id": product, "variants": variants}
                for product, variants in sources.product_ids(card).items()
            ],
        }
        for card in cards[:20]
    ]  # fmt: skip
    return text({"cards": found, "incomplete": incomplete or len(cards) > 20})


@mcp.tool(structured_output=False)
async def get_price(product_id: int, reverse: bool = False) -> str:
    """Cardmarket's trend and 1, 7 and 30-day average sale prices, with the date of the file.

    reference is the cautious price that every verdict starts from. reverse is for reverse holos.
    """
    price = priced(product_id)
    suffix = "_holo" if reverse else ""
    return text({
        "name": price["name"],
        **{k: price[k + suffix] for k in ("trend", "avg1", "avg7", "avg30")},
        "reference": deals.reference(price, reverse),
        "prices_of": prices_date(),
        "cardmarket": radar.cardmarket_link(product_id),
    })  # fmt: skip


@mcp.tool(structured_output=False)
async def preview_deal(
    condition: Condition,
    language: Language,
    seller_type: SellerType,
    product_id: int | None = None,
    price: Money | None = None,
    extra_costs: Money = Decimal(0),
    reverse: bool = False,
    platform: Platform | None = None,
    expected_sale: Money | None = None,
) -> str:
    """Verdict on buying one card: buy or pass, with the maximum price to pay.

    price is what the seller asks; without it only the maximum is given. extra_costs are postage
    and buyer protection. platform is where it would be resold (chosen by value if left out).
    seller_type private or margin_dealer pays BTW on the margin only, btw_dealer on the full price
    (cautious: BTW that can be claimed back on a Dutch invoice is not counted here).
    Graded and first edition cards are not priced by Cardmarket's file: ask for recent sales of
    the same card and grade, and pass their typical price as expected_sale.
    """
    s = store.settings()
    if expected_sale is not None:
        sale, resale = expected_sale, platform or "cardmarket"
    elif product_id is not None:
        reference = deals.reference(priced(product_id), reverse)
        if reference is None:
            raise ValueError(
                f"Cardmarket has no recent sales of product {product_id}; pass expected_sale"
            )
        sale, resale = deals.best_sale(reference, condition, language, s, platform)
    else:
        raise ValueError("pass a product_id, or expected_sale for a graded card")
    result = deals.evaluate([(sale, resale)], price, extra_costs, seller_type, s)
    return text(result | {"resell_on": resale, "prices_of": prices_date()})


@mcp.tool(structured_output=False)
async def preview_lot(
    cards: Annotated[list[LotCard], Field(min_length=1, max_length=200)],
    seller_type: SellerType,
    price: Money | None = None,
    extra_costs: Money = Decimal(0),
) -> str:
    """Verdict on buying several cards for one price.

    List only cards that are readable in the photo. Cards too cheap to sell alone, or without a
    price, count as 0 and are listed under ignored.
    """
    s = store.settings()
    sales, ignored = [], []
    for card in cards:
        reference = deals.reference(store.price(card.product_id) or {}, card.reverse)
        sale = deals.ZERO
        if reference is not None:
            sale, resale = deals.best_sale(reference, card.condition, card.language, s)
        if sale < s.min_single_price or sale == 0:
            ignored.append(
                {"product_id": card.product_id, "price": sale, "quantity": card.quantity}
            )
        else:
            sales += [(sale, resale)] * card.quantity
    rest = sum((c["price"] * c["quantity"] for c in ignored), deals.ZERO)
    result = deals.evaluate(sales, price, extra_costs, seller_type, s, rest)
    return text(
        result | {"cards_counted": len(sales), "ignored": ignored, "prices_of": prices_date()}
    )


@mcp.tool(structured_output=False)
async def watch_card(product_id: int, target: Money) -> str:
    """Have the radar report this card when its Cardmarket reference is at or below target."""
    priced(product_id)
    store.watch(product_id, str(target))
    return "ok"


@mcp.tool(structured_output=False)
async def unwatch_card(product_id: int) -> str:
    """Stop watching a card."""
    store.unwatch(product_id)
    return "ok"


@mcp.tool(structured_output=False)
async def list_radar(limit: Annotated[int, Field(ge=1, le=20)] = 10) -> str:
    """Watched cards that reached their target, then cards in the price band that moved.

    Each has a maximum price to pay for a near mint English copy from a private seller, and
    search links for the owner. Open one only when the owner asks for it. A card that was sent is
    left out for 14 days. sales_days (days with a sale, out of the last two weeks) is null until
    a week of price files is stored. max_buy_price is null when a watched card leaves no profit.
    The prices are for the print in variants only. other_versions have the same name and number but
    their own price: always tell the owner which print is meant and what the others are worth.
    avg30_holo is the price of a reverse or foil print that shares a product with a plain one.
    An empty list means nothing to report.
    """
    s, today = store.settings(), date.today()
    watches = store.watches()
    sent = store.sent_since((today - timedelta(days=QUIET_DAYS)).isoformat())
    unknown = store.unknown_since((today - timedelta(days=UNKNOWN_DAYS)).isoformat())
    found = []
    for product_id, target in watches.items():
        price = store.price(product_id) or {}
        reference = deals.reference(price)
        if reference is not None and reference <= Decimal(target) and product_id not in sent:
            found.append(("watch", price, None))
    band = store.band(float(s.band_low), float(s.band_high))
    found += radar.candidates(band, store.history(14), sent | unknown | watches.keys())

    result, lookups = [], 0
    for kind, price, days in found:
        if len(result) == limit:
            break
        product_id = price["product_id"]
        reference = deals.reference(price)
        sale = deals.best_sale(reference, "NM", "en", s)
        maximum = deals.evaluate([sale], None, deals.ZERO, "private", s)["max_buy_price"]
        worthwhile = maximum and maximum * 100 >= reference * s.radar_min_share_pct
        if kind != "watch" and not worthwhile:
            continue
        if not store.card(product_id):
            if lookups == MAX_LOOKUPS:
                continue
            lookups += 1
        try:
            card = await tcgdex.identify(product_id, price["name"])
            if not card:
                store.mark_unknown(product_id, today.isoformat())
        except httpx.HTTPError:
            card = None
        if not card:
            if kind != "watch":
                continue
            card = {"name": radar.plain_name(price["name"])}
        # A watched card is searched up to its target.
        ceiling = Decimal(watches[product_id]) if kind == "watch" else maximum
        result.append({
            "signal": kind,
            "product_id": product_id,
            "name": card["name"],
            "number": card.get("number"),
            "set": card.get("set"),
            "variants": card.get("variants"),
            "other_versions": [
                other | {k: price.get(k) for k in ("avg30", "avg30_holo")}
                for other in card.get("others", [])
                for price in [store.price(other["product_id"]) or {}]
            ],
            **{k: price[k] for k in ("trend", "avg7", "avg30")},
            "sales_days": days,
            "max_buy_price": maximum,
            "cardmarket": radar.cardmarket_link(product_id),
            "search": radar.links(card["name"], card.get("number"), ceiling, card.get("french")),
        })  # fmt: skip
        store.mark_sent(product_id, today.isoformat())
    return text({"prices_of": prices_date(), "cards": result})


@mcp.tool(structured_output=False)
async def add_purchase(
    cards: Annotated[list[BoughtCard], Field(min_length=1, max_length=200)],
    price: Money,
    purchase_date: date,
    purchase_platform: str,
    seller_type: SellerType,
    extra_costs: Money = Decimal(0),
    input_btw: Money = Decimal(0),
    order_ref: str | None = None,
) -> str:
    """Record bought cards, one entry per physical card.

    price is the total for all cards; with several cards it is split by market value. A graded,
    first edition or unpriced card in a lot needs its own value, from recent sales.
    seller_type own_collection is for the owner's private cards from before the business.
    input_btw is the Dutch BTW on a btw_dealer's invoice. order_ref is the platform's order
    number, never a name.
    """
    s = store.settings()
    weights = [
        card.value if card.value is not None or card.grade else market_value(card, s)
        for card in cards
    ]
    missing = [card.name for card, weight in zip(cards, weights, strict=True) if weight is None]
    if len(cards) > 1 and missing:
        raise ValueError(f"no market price to split the total by; give a value for: {missing}")
    weights = [weight or deals.ZERO for weight in weights]
    known = {(i.purchase_platform, i.purchase_ref) for i in store.items() if not i.void}
    shares = zip(
        *(deals.allocate(total, weights) for total in (price, extra_costs, input_btw)), strict=True
    )
    items = store.add_items([
        Item(
            **card.model_dump(exclude={"value"}),
            purchase_date=purchase_date,
            purchase_platform=purchase_platform,
            purchase_ref=order_ref,
            seller_type=seller_type,
            price=share,
            extra_costs=extra,
            input_btw=btw,
        )
        for card, (share, extra, btw) in zip(cards, shares, strict=True)
    ])  # fmt: skip
    result: dict[str, Any] = {
        "items": [{"id": i.id, "name": i.name, "price": i.price} for i in items]
    }
    warnings = []
    if seller_type == "private" and price >= STATEMENT_FROM:
        warnings.append(
            "500 euros or more from one private seller: keep a signed inkoopverklaring."
        )
    if order_ref and (purchase_platform, order_ref) in known:
        warnings.append("This order was recorded before: void these items if it is a repeat.")
    if any(reports.changes_closed_quarter(None, item) for item in items):
        warnings.append(CLOSED_QUARTER)
    if warnings:
        result["warnings"] = warnings
    return text(result)


@mcp.tool(structured_output=False)
async def update_item(item_id: int, changes: dict[str, Any]) -> str:
    """Correct an item, or record its listing. The previous values stay in its history.

    To list a card: listed_on (cardmarket or vinted), listed_price and listed_date. void: true
    takes a mistaken entry out of all figures; there is no delete. sale: null undoes a sale, for
    example after a return; sale with some fields corrects only those.
    """
    if "id" in changes:
        raise ValueError("id cannot change")
    item = store.item(item_id)
    if item.sale and isinstance(changes.get("sale"), dict):
        changes = changes | {"sale": item.sale.model_dump() | changes["sale"]}
    updated = Item.model_validate(item.model_dump() | changes)
    store.save_item(updated, "update")
    result: dict[str, Any] = {"item": updated}
    if reports.changes_closed_quarter(item, updated):
        result["warning"] = CLOSED_QUARTER
    return text(result)


@mcp.tool(structured_output=False)
async def record_sale(item_id: int, sale: Sale) -> str:
    """Record the sale of one item, with the real fee and postage. Returns its BTW and profit.

    order_ref is the platform's order number, never a name.
    """
    item = store.item(item_id)
    if item.void or item.sale:
        raise ValueError(f"item {item_id} is already {'void' if item.void else 'sold'}")
    sold = Item.model_validate(item.model_dump() | {"sale": sale})
    store.save_item(sold, "sale")
    result = {"id": item_id, "btw": deals.item_vat(sold), "profit": deals.item_profit(sold)}
    if reports.changes_closed_quarter(item, sold):
        result["warning"] = CLOSED_QUARTER
    return text(result)


@mcp.tool(structured_output=False)
async def list_stock() -> str:
    """Unsold cards: cost, where they are listed and how many days they have been held."""
    stock = [i for i in store.items() if not i.void and not i.sale]
    return text({
        "cards": len(stock),
        "invested": sum((i.price + i.extra_costs for i in stock), deals.ZERO),
        "items": [
            {
                **i.model_dump(exclude={"sale", "void", "input_btw"}, exclude_none=True),
                "days_held": (date.today() - i.purchase_date).days,
            }
            for i in stock
        ],
    })  # fmt: skip


@mcp.tool(structured_output=False)
async def get_item_history(item_id: int) -> str:
    """Every recorded state of an item, oldest first."""
    return text(store.events(item_id))


@mcp.tool(structured_output=False)
async def list_price_changes() -> str:
    """Listed cards whose price should change by more than 10% and 1 euro.

    A card worth less than min_single_price is always listed, with the advice to sell it in a lot.

    The owner changes the prices on the site; record each one with update_item afterwards.
    """
    items = store.items()
    ids = {i.product_id for i in items if i.product_id}
    prices = {i: p for i in ids if (p := store.price(i))}
    changes = reports.reprice(items, prices, store.settings())
    return text({"prices_of": prices_date(), "changes": changes})


@mcp.tool(structured_output=False)
async def get_quarter_report(quarter: str) -> str:
    """Purchases, sales, profit and BTW figures of a quarter such as 2027-Q1, with a CSV.

    BTW is given for both margin scheme methods. Which one applies is for the owner or a tax
    adviser to decide. carried_in is the negative margin left from earlier quarters, already
    taken off the globalisation BTW.
    """
    return text(reports.quarter(store.items(), quarter))


@mcp.tool(structured_output=False)
async def get_settings() -> str:
    """Fees, thresholds, trip cost, and the condition, language and platform factors."""
    return text(store.settings())


@mcp.tool(structured_output=False)
async def set_settings(changes: dict[str, Any]) -> str:
    """Change settings by name. condition_factors and language_factors are merged per key."""
    current = store.settings().model_dump()
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(current.get(key), dict):
            value = current[key] | value
        current[key] = value
    settings = Settings.model_validate(current)
    store.set_meta("settings", settings.model_dump_json())
    return text(settings)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    threading.Thread(target=sources.refresh_forever, args=(store,), daemon=True).start()
    mcp.run(transport="streamable-http")
