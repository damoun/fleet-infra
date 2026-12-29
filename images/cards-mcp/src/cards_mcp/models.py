from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Money = Annotated[Decimal, Field(ge=0, le=100000, decimal_places=2)]
Factor = Annotated[Decimal, Field(ge=0, le=5)]
Factor100 = Annotated[Decimal, Field(ge=0, le=100)]
Condition = Literal["MT", "NM", "EX", "GD", "LP", "PL", "PO"]
Language = Literal["en", "fr", "de", "es", "it", "pt", "nl", "ja", "ko", "zh"]
Platform = Literal["cardmarket", "vinted"]
# Who sold the card to us decides the BTW scheme. own_collection is private
# property from before the business, outside the BTW figures.
SellerType = Literal["private", "margin_dealer", "btw_dealer", "own_collection"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Settings(Strict):
    """Estimates until checked against real sales and the platforms' own fee pages."""

    cardmarket_fee_pct: Factor100 = Decimal(5)
    vinted_fee_pct: Factor100 = Decimal(0)
    # Asking price as a share of the Cardmarket reference price.
    cardmarket_factor: Factor = Decimal(1)
    vinted_factor: Factor = Decimal("0.85")
    packaging: Money = Decimal("0.50")
    trip_cost: Money = Decimal("2.00")
    parcels_per_trip: Annotated[int, Field(ge=1)] = 2
    min_profit: Money = Decimal(8)
    min_return_pct: Annotated[Decimal, Field(ge=0, le=1000)] = Decimal(30)
    # Below this a card is not worth listing on its own.
    min_single_price: Money = Decimal(3)
    band_low: Money = Decimal(15)
    band_high: Money = Decimal(50)
    # The radar skips cards whose maximum price is a smaller share of the
    # reference than this: nobody sells that far below the market.
    radar_min_share_pct: Factor100 = Decimal(40)
    condition_factors: dict[Condition, Factor] = {
        "MT": Decimal(1),
        "NM": Decimal(1),
        "EX": Decimal("0.8"),
        "GD": Decimal("0.6"),
        "LP": Decimal("0.5"),
        "PL": Decimal("0.35"),
        "PO": Decimal("0.2"),
    }
    # Languages not named here use other_language_factor.
    language_factors: dict[Language, Factor] = {"en": Decimal(1), "ja": Decimal(1)}
    other_language_factor: Factor = Decimal("0.85")


class LotCard(Strict):
    product_id: int
    condition: Condition
    language: Language
    reverse: bool = False
    quantity: Annotated[int, Field(ge=1, le=100)] = 1


class NewCard(Strict):
    name: str
    product_id: int | None = None
    set_name: str | None = None
    number: str | None = None
    condition: Condition
    language: Language
    reverse: bool = False
    grade: Annotated[str | None, Field(description="e.g. PSA 10, for a graded card")] = None


class BoughtCard(NewCard):
    value: Annotated[
        Money | None,
        Field(description="Market value, to split a lot price; needed when there is no price"),
    ] = None


class Sale(Strict):
    platform: str
    date: date
    price: Money
    # Postage the buyer paid to us, and postage we paid. Zero on Vinted, where
    # the buyer pays the carrier through Vinted.
    shipping_received: Money = Decimal(0)
    shipping_paid: Money = Decimal(0)
    fee: Money = Decimal(0)
    packaging: Money = Decimal(0)
    order_ref: str | None = None


class Item(NewCard):
    id: int = 0
    purchase_date: date
    purchase_platform: str
    purchase_ref: str | None = None
    seller_type: SellerType
    price: Money
    # Postage and buyer protection on the purchase.
    extra_costs: Money = Decimal(0)
    # Dutch BTW on the purchase invoice, for btw_dealer only.
    input_btw: Money = Decimal(0)
    listed_on: Platform | None = None
    listed_price: Money | None = None
    listed_date: date | None = None
    sale: Sale | None = None
    void: bool = False

    @model_validator(mode="after")
    def consistent(self) -> "Item":
        if self.input_btw and self.seller_type != "btw_dealer":
            raise ValueError("input_btw is only for seller_type btw_dealer")
        if self.input_btw and self.input_btw >= self.price:
            raise ValueError("input_btw must be lower than price, which includes it")
        if self.listed_on and self.listed_price is None:
            raise ValueError("listed_on needs listed_price")
        # The server runs in UTC, so the owner's date can be one day ahead.
        latest = date.today() + timedelta(days=1)
        if self.purchase_date > latest or (self.sale and self.sale.date > latest):
            raise ValueError("the date is in the future")
        if self.sale and self.sale.date < self.purchase_date:
            raise ValueError("the sale is dated before the purchase")
        return self
