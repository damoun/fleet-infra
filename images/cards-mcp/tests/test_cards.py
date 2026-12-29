import asyncio
import json
from datetime import date
from decimal import Decimal as D

import httpx
import pytest
from pydantic import ValidationError

from cards_mcp import deals, radar, reports, sources
from cards_mcp.models import Item, Sale, Settings
from cards_mcp.store import Store

NO_TRIP = Settings(trip_cost=0)


def guide(product_id=1, trend=30, avg1=30, avg7=30, avg30=30, **extra):
    averages = {"trend": trend, "avg1": avg1, "avg7": avg7, "avg30": avg30}
    return {"idProduct": product_id, "low": 0.02, **averages, **extra}


def item(price="15", seller="private", sale=None, **extra):
    base = {
        "name": "Zubat", "product_id": 1, "condition": "NM", "language": "en",
        "purchase_date": "2027-01-05", "purchase_platform": "vinted",
    }  # fmt: skip
    return Item(**base | {"seller_type": seller, "price": price, "sale": sale} | extra)


def sale(price="30", day="2027-02-01", **extra):
    return Sale(platform="cardmarket", date=day, price=price, **extra)


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "cards.db")


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    import importlib

    from cards_mcp import server

    return importlib.reload(server)


def call(tool, **arguments):
    return json.loads(asyncio.run(tool(**arguments)))


# Deals


def test_plan_example_leaves_ten_forty():
    result = deals.evaluate([(D(30), "cardmarket")], D(15), D(0), "private", NO_TRIP)
    assert (result["selling_costs"], result["btw"], result["profit"]) == (
        D(2),
        D("2.60"),
        D("10.40"),
    )
    assert result["verdict"] == "buy"


def test_maximum_price_is_the_last_accepted_cent():
    s = Settings()
    maximum = deals.evaluate([(D(30), "cardmarket")], None, D(2), "private", s)["max_buy_price"]
    at = deals.evaluate([(D(30), "cardmarket")], maximum, D(2), "private", s)
    above = deals.evaluate([(D(30), "cardmarket")], maximum + D("0.01"), D(2), "private", s)
    assert (at["verdict"], above["verdict"]) == ("buy", "pass")
    assert at["profit"] >= s.min_profit


def test_return_threshold_applies_to_dear_cards():
    s = Settings(trip_cost=0, min_profit=0)
    maximum = deals.evaluate([(D(100), "vinted")], None, D(0), "own_collection", s)["max_buy_price"]
    assert maximum == D("76.53")  # 99.50 / 1.30, rounded down


def test_cheap_card_and_empty_lot_are_passed():
    assert (
        deals.evaluate([(D(5), "vinted")], None, D(0), "private", Settings())["verdict"] == "pass"
    )
    assert deals.evaluate([], D(1), D(0), "private", Settings())["verdict"] == "pass"


def test_btw_by_seller():
    assert deals.vat(D(121), D(100), "btw_dealer") == D(21)
    assert deals.vat(D("36.30"), D("24.20"), "margin_dealer") == D("2.10")
    assert deals.vat(D(10), D(20), "private") == 0
    assert deals.vat(D(10), D(0), "own_collection") == 0


def test_reference_is_the_lowest_average_and_skips_missing_ones():
    row = {
        "trend": 30,
        "avg7": 25.5,
        "avg30": 28,
        "trend_holo": 0,
        "avg7_holo": None,
        "avg30_holo": 4,
    }
    assert deals.reference(row) == D("25.5")
    assert deals.reference(row, reverse=True) == D(4)
    assert deals.reference({"trend": 0, "avg7": None, "avg30": None}) is None


def test_sale_price_factors():
    s = Settings()
    assert deals.sale_price(D(40), "EX", "fr", "vinted", s) == D("23.12")
    assert deals.sale_price(D(40), "NM", "en", "cardmarket", s) == D(40)


def test_allocation_is_exact():
    shares = deals.allocate(D(10), [D(1), D(1), D(1)])
    assert sum(shares) == D(10) and max(shares) - min(shares) <= D("0.01")
    assert deals.allocate(D(10), [D(0), D(0)]) == [D(5), D(5)]


# Store


def test_prices_reload_and_reject_a_truncated_file(store):
    names = {n: f"Card {n}" for n in range(1, 11)}
    store.load_prices("2027-01-01T02:00:00+0100", [guide(n) for n in names], names)
    with pytest.raises(ValueError, match="not loaded"):
        store.load_prices("2027-01-02T02:00:00+0100", [guide(1)], names)
    assert store.meta("prices_created").startswith("2027-01-01") and store.price(10)
    store.load_prices("2027-01-02T02:00:00+0100", [guide(n, avg1=31) for n in names], names)
    assert store.history(14)[1] == [30, 31]
    store.load_prices("2027-06-01T02:00:00+0200", [guide(n) for n in names], names)
    assert store.history(14)[1] == [30]


def test_empty_price_file_is_rejected(store):
    with pytest.raises(ValueError):
        store.load_prices("2027-01-01T02:00:00+0100", [], {})


def test_ledger_keeps_every_state(store):
    [saved] = store.add_items([item()])
    store.save_item(saved.model_copy(update={"void": True}), "update")
    assert store.item(saved.id).void
    assert [(e["action"], e["void"]) for e in store.events(saved.id)] == [
        ("purchase", False),
        ("update", True),
    ]


# Radar


def row(**changes):
    return {"product_id": 1, "name": "Zubat [Bite]", "trend": 20, "avg1": 20, "avg7": 20,
            "avg30": 20} | changes  # fmt: skip


def test_signals():
    assert radar.signal(row()) is None
    assert radar.signal(row(avg7=15, avg1=15, trend=18)) == "drop"
    assert radar.signal(row(avg7=23, avg1=24, trend=22)) == "rise"
    assert radar.signal(row(avg7=2, avg1=1, trend=18)) is None
    assert radar.signal(row(avg1=None)) is None


def test_untraded_cards_are_dropped_once_there_is_history():
    drop = row(avg7=15, avg1=15, trend=18)
    assert radar.candidates([drop], {}, set()) == [("drop", drop, None)]
    assert radar.candidates([drop], {1: [15.0] * 7}, set()) == []
    assert radar.candidates([drop], {1: [15.0, 16, 15, 16, 15, 16, 15]}, set())[0][2] == 6
    assert radar.candidates([drop], {}, {1}) == []


def test_links_escape_the_name():
    links = radar.links("N's Zoroark ex & co", "57", D("22.80"), "Zoroark de N")
    assert links["vinted"].endswith(
        "search_text=N%27s+Zoroark+ex+%26+co+57&price_to=22&order=newest_first"
    )
    assert "Zoroark%20de%20N%2057" in links["leboncoin"] and "min-22" in links["leboncoin"]
    assert "#PriceCentsTo:2200|" in links["marktplaats"]


# Reports


def test_quarter_compares_both_margin_methods():
    items = [
        item("15", sale=sale("30"), id=1),
        item("20", sale=sale("10"), id=2),
        item("40", id=3),
        item("99", sale=sale("99"), id=4, void=True),
        item("0", "own_collection", sale=sale("50"), id=5),
        item("121", "btw_dealer", sale=sale("242"), id=6, input_btw="21"),
        item("15", sale=sale("30", "2027-04-01"), id=7, purchase_date="2026-12-31"),
    ]
    report = reports.quarter(items, "2027-Q1")
    margin = report["margin_scheme"]
    assert (report["bought"], report["sold"]) == (5, 4)
    assert (margin["sales"], margin["purchases_this_quarter"]) == (D(40), D(75))
    assert margin["individual_method_btw"] == D("2.60")
    assert (margin["globalisation_method_margin"], margin["globalisation_method_btw"]) == (
        D(-35),
        0,
    )
    assert report["normal_scheme"] == {
        "sales": D(242),
        "btw": D(42),
        "input_btw_this_quarter": D(21),
    }
    assert report["own_collection_sales"] == D(50)
    assert report["profit"] == D("12.40") + D(-10) + D(100)
    lines = report["csv"].splitlines()
    assert len(lines) == 6 and all(len(line.split(",")) == len(reports.COLUMNS) for line in lines)
    with pytest.raises(ValueError):
        reports.quarter(items, "Q1")


def test_sale_shipping_and_fees_count():
    sold = item(sale=sale("30", shipping_received="4", shipping_paid="3.50", fee="1.50"))
    assert deals.item_vat(sold) == D("3.30")
    assert deals.item_profit(sold) == D("10.70")


def test_reprice_only_worthwhile_changes():
    def listed(price, **extra):
        return item(listed_on="cardmarket", listed_price=price, **extra)

    prices = {1: row(), 2: row(trend=0.1, avg7=0.1, avg30=0.1)}
    items = [
        listed("21.50"), listed("30", id=9), listed("0.50", product_id=2, id=8),
        listed("30", grade="PSA 10"), item(), listed("30", sale=sale()),
    ]  # fmt: skip
    changes = {c["id"]: c["advice"] for c in reports.reprice(items, prices, Settings())}
    assert changes == {9: D(20), 8: "sell in a lot"}


# Sources


CARD = {
    "id": "base3-57", "localId": "57", "name": "Zubat",
    "set": {"name": "Fossil", "cardCount": {"official": 62}},
    "variants_detailed": [
        {"type": "Normal", "thirdParty": {"cardmarket": 273918}},
        {"type": "Normal", "stamp": ["1st Edition"], "thirdParty": {"cardmarket": 273918}},
        {"type": "Normal", "thirdParty": None},
    ],
}  # fmt: skip


def dex(store, seen=None):
    def handler(request):
        path = request.url.path
        if seen is not None:
            seen.append(path)
        if path.endswith("/cards"):
            return httpx.Response(200, json=[
                {"id": "base3-57", "localId": "57"}, {"id": "x-157", "localId": "157"},
                {"id": "A2b-057", "localId": "057"},
            ])  # fmt: skip
        if path == "/v2/fr/cards/base3-57":
            return httpx.Response(200, json=CARD | {"name": "Nosferapti"})
        if path.endswith("base3-57"):
            return httpx.Response(200, json=CARD)
        return httpx.Response(404)

    return sources.Tcgdex(store, httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_find_filters_by_number_and_lists_products(store):
    seen = []
    [card] = asyncio.run(dex(store, seen).find("Zubat", "057/062", "nl"))
    assert sources.product_ids(card) == {273918: ["Normal", "Normal 1st Edition"]}
    assert seen == ["/v2/en/cards", "/v2/en/cards/base3-57"]


def test_identify_is_cached(store):
    seen = []
    client = dex(store, seen)
    first = asyncio.run(client.identify(273918, "Zubat [Supersonic | Leech Life]"))
    assert (first["name"], first["number"], first["set"]) == ("Zubat", "57", "Fossil")
    assert first["french"] == "Nosferapti"
    requests = len(seen)
    assert asyncio.run(client.identify(273918, "Zubat")) == first and len(seen) == requests
    assert asyncio.run(client.identify(5, "Zubat [Bite]")) is None
    assert not any("A2b" in path for path in seen)


def test_refresh_skips_an_unchanged_file(store):
    gets = []

    def handler(request):
        headers = {"last-modified": "today"}
        if request.method == "HEAD":
            return httpx.Response(200, headers=headers)
        gets.append(request.url.path)
        if "priceGuide" in request.url.path:
            body = {"createdAt": "2027-01-01T02:00:00+0100", "priceGuides": [guide(1), guide(2)]}
        else:
            body = {"products": [{"idProduct": 1, "name": "Zubat"}]}
        return httpx.Response(200, headers=headers, json=body)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        assert sources.refresh(store, http) and not sources.refresh(store, http)
    assert len(gets) == 2 and store.price(1) and store.price(2) is None


# Tools


def load(server, *guides):
    names = {g["idProduct"]: f"Zubat {g['idProduct']}" for g in guides}
    server.store.load_prices("2027-01-01T02:00:00+0100", list(guides), names)


def test_ledger_tools_round_trip(server):
    load(server, guide(1), guide(2, trend=10, avg7=10, avg30=10))
    cards = [
        {"name": "A", "product_id": 1, "condition": "NM", "language": "en"},
        {"name": "B", "product_id": 2, "condition": "NM", "language": "en"},
    ]
    arguments = {
        "cards": [server.NewCard(**c) for c in cards], "price": D(600), "purchase_platform": "x",
        "purchase_date": date(2027, 1, 5), "seller_type": "private",
    }  # fmt: skip
    bought = call(server.add_purchase, **arguments)
    assert [i["price"] for i in bought["items"]] == ["450.00", "150.00"] and "warning" in bought
    result = call(server.record_sale, item_id=1, sale=sale("500"))
    assert result["btw"] == "8.68"
    with pytest.raises(ValueError, match="already sold"):
        call(server.record_sale, item_id=1, sale=sale("500"))
    assert call(server.list_stock)["cards"] == 1
    call(server.update_item, item_id=1, changes={"sale": None})
    assert call(server.list_stock)["cards"] == 2
    call(server.update_item, item_id=1, changes={"void": True})
    assert call(server.list_stock)["cards"] == 1
    with pytest.raises(ValidationError):
        call(server.update_item, item_id=2, changes={"prize": 3})


def test_graded_cards_need_an_expected_sale(server):
    common = {"condition": "MT", "language": "en", "seller_type": "private"}
    with pytest.raises(ValueError, match="expected_sale"):
        call(server.evaluate_deal, **common)
    load(server, guide(1, trend=0, avg7=None, avg30=None))
    with pytest.raises(ValueError, match="no recent sales"):
        call(server.evaluate_deal, product_id=1, **common)
    assert (
        call(server.evaluate_deal, expected_sale=D(700), price=D(400), **common)["verdict"] == "buy"
    )


def test_lot_ignores_bulk_and_unknown_cards(server):
    load(server, guide(1), guide(2, trend=0.1, avg7=0.1, avg30=0.1))
    cards = [
        server.LotCard(product_id=p, condition="NM", language="en", quantity=2) for p in (1, 2, 3)
    ]
    result = call(server.evaluate_lot, cards=cards, seller_type="private")
    assert result["cards_counted"] == 2 and result["expected_sale"] == "60.00"
    assert [i["product_id"] for i in result["ignored"]] == [2, 3]


def test_radar_reports_known_affordable_cards_once(server, monkeypatch):
    def drop(product_id, avg30):
        now = avg30 * 0.75
        return guide(product_id, trend=avg30 * 0.9, avg1=now, avg7=now, avg30=avg30)

    # 273918 is known to the fake TCGdex; 2 is not; 4 leaves no room for profit; 3 is watched.
    load(server, drop(273918, 48), drop(2, 48), guide(3), drop(4, 20))
    monkeypatch.setattr(server, "tcgdex", dex(server.store))
    asyncio.run(server.watch_card(3, D(31)))
    cards = call(server.run_radar)["cards"]
    assert [(c["signal"], c["product_id"]) for c in cards] == [("watch", 3), ("drop", 273918)]
    assert "price_to=31" in cards[0]["search"]["vinted"]
    assert cards[1]["number"] == "57" and D(14) < D(cards[1]["max_buy_price"]) < 36
    assert server.store.unknown_since("2000-01-01") == {2, 3}
    assert call(server.run_radar)["cards"] == []


def test_settings_merge_and_validate(server):
    merged = call(server.set_settings, changes={"condition_factors": {"EX": 0.7}, "min_profit": 5})
    assert merged["condition_factors"]["EX"] == "0.7" and merged["condition_factors"]["NM"] == "1"
    assert server.store.settings().min_profit == 5
    with pytest.raises(ValidationError):
        call(server.set_settings, changes={"vinted_fee": 5})
