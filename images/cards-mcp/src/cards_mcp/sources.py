"""The two outside sources: Cardmarket's public price files and TCGdex."""

import asyncio
import logging
import re
import time

import httpx

from .radar import plain_name
from .store import Store

PRICES = "https://downloads.s3.cardmarket.com/productCatalog/priceGuide/price_guide_6.json"
PRODUCTS = "https://downloads.s3.cardmarket.com/productCatalog/productList/products_singles_6.json"
TCGDEX = "https://api.tcgdex.net/v2"
CHECK_EVERY = 3600
# A name on more cards than this ("Pikachu") costs too many requests to identify.
MAX_CANDIDATES = 60

# Sets of the phone game, in card ids such as "A2b-012" and "P-A-001".
POCKET = re.compile(r"(P-A|[AB]\d+[a-z]?)-")

log = logging.getLogger(__name__)


def refresh(store: Store, http: httpx.Client) -> bool:
    """Load the price file when it changed since the last time."""
    modified = http.head(PRICES).raise_for_status().headers.get("last-modified", "")
    if modified and modified == store.meta("prices_modified"):
        return False
    guide = http.get(PRICES).raise_for_status().json()
    created, guides = guide["createdAt"], guide["priceGuides"]
    products = http.get(PRODUCTS).raise_for_status().json()["products"]
    count = store.load_prices(created, guides, {p["idProduct"]: p["name"] for p in products})
    store.set_meta("prices_modified", modified)
    log.info("loaded %d prices of %s", count, created)
    return True


def refresh_forever(store: Store) -> None:
    while True:
        try:
            with httpx.Client(timeout=120) as http:
                refresh(store, http)
        except Exception:
            log.exception("price refresh failed; keeping the prices already loaded")
        time.sleep(CHECK_EVERY)


def same_number(printed: str, local_id: str) -> bool:
    """ "057/062" on the card is "57" or "057" in TCGdex."""

    def bare(value: str) -> str:
        return value.split("/")[0].strip().lstrip("0").upper()

    return bare(printed) == bare(local_id)


def product_ids(card: dict) -> dict[int, list[str]]:
    """Cardmarket products of a card, each with the variants it covers."""
    found: dict[int, list[str]] = {}
    for variant in card.get("variants_detailed") or []:
        product = (variant.get("thirdParty") or {}).get("cardmarket")
        if product:
            size = variant.get("size")
            parts = [
                variant.get("type"),
                variant.get("subtype"),
                variant.get("foil"),
                *(variant.get("stamp") or []),
                size if size != "standard" else None,
            ]
            label = " ".join(p for p in parts if p)
            if label not in found.setdefault(product, []):
                found[product].append(label)
    product = ((card.get("pricing") or {}).get("cardmarket") or {}).get("idProduct")
    if product and not found:
        found[product] = []
    return found


class Tcgdex:
    def __init__(self, store: Store, http: httpx.AsyncClient):
        self.store, self.http = store, http
        self.slots = asyncio.Semaphore(6)

    async def _get(self, path: str, **params: str) -> dict | list | None:
        async with self.slots:
            response = await self.http.get(f"{TCGDEX}/{path}", params=params)
        if response.status_code == 404:
            return None
        return response.raise_for_status().json()

    async def _briefs(self, language: str, name: str) -> list[dict]:
        briefs = await self._get(f"{language}/cards", name=name) or []
        return [b for b in briefs if not POCKET.match(b["id"])]

    async def _cards(self, language: str, briefs: list[dict]) -> list[dict]:
        cards = await asyncio.gather(*(self._get(f"{language}/cards/{b['id']}") for b in briefs))
        return [c for c in cards if c]

    async def find(self, name: str, number: str | None, language: str) -> tuple[list[dict], bool]:
        """Matching cards, and whether there were too many to look at all of them."""
        # TCGdex has no Dutch; Dutch cards carry the English names' numbers.
        language = "en" if language == "nl" else language
        briefs = await self._briefs(language, name)
        if number:
            briefs = [b for b in briefs if same_number(number, b["localId"])]
        cards = await self._cards(language, briefs[:MAX_CANDIDATES])
        total = number.split("/")[1].strip().lstrip("0") if number and "/" in number else None
        if total:
            exact = [c for c in cards if str(c["set"]["cardCount"]["official"]) == total]
            cards = exact or cards
        return [c for c in cards if product_ids(c)], len(briefs) > MAX_CANDIDATES

    async def identify(self, product_id: int, product_name: str) -> dict | None:
        """Name, number, set and French name of a Cardmarket product.

        None when TCGdex does not link the product, as for Japanese-only sets.
        """
        if not (card := self.store.card(product_id)):
            briefs = await self._briefs("en", plain_name(product_name))
            if len(briefs) > MAX_CANDIDATES:
                return None
            # There is no search by product, so keep every product met on the way.
            for found in await self._cards("en", briefs):
                products = product_ids(found)
                for product, variants in products.items():
                    self.store.save_card(
                        product,
                        {
                            "id": found["id"],
                            "name": found["name"],
                            "number": found["localId"],
                            "set": found["set"]["name"],
                            "variants": variants,
                            "others": [
                                {"product_id": other, "variants": other_variants}
                                for other, other_variants in products.items()
                                if other != product
                            ],
                        },
                    )
            if not (card := self.store.card(product_id)):
                return None
        if "french" not in card:
            french = await self._get(f"fr/cards/{card['id']}")
            card["french"] = french["name"] if french else None
            self.store.save_card(product_id, card)
        return card
