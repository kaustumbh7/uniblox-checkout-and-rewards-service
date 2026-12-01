"""Request bodies and bounded parameters. StrictInt rejects "2", 2.5 and true instead
of coercing them; extra="forbid" rejects misspelled fields instead of ignoring them.

The upper bounds keep every accepted value inside its database column: a price of at
most 10^12 cents times a quantity of at most 1000 is at most 10^15, far below the
BIGINT limit (about 9.2 * 10^18), and stock and product ids fit a 32-bit INTEGER."""
from typing import Annotated

from fastapi import Path
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints, model_validator

MAX_PRICE_CENTS = 1_000_000_000_000
MAX_STOCK = 1_000_000_000
MAX_BIGINT = 2**63 - 1
MAX_INTEGER = 2**31 - 1

ProductId = Annotated[int, Path(ge=1, le=MAX_INTEGER)]

# Spaces are stripped before the length check, so "   " is invalid just like "".
CouponCode = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class ItemQuantity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quantity: StrictInt = Field(ge=1, le=1000)


class CheckoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_total_cents: StrictInt = Field(ge=0, le=MAX_BIGINT)
    coupon_code: CouponCode | None = None


class ProductUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    price_cents: StrictInt | None = Field(default=None, gt=0, le=MAX_PRICE_CENTS)
    stock: StrictInt | None = Field(default=None, ge=0, le=MAX_STOCK)

    @model_validator(mode="after")
    def at_least_one_field(self):
        if self.price_cents is None and self.stock is None:
            raise ValueError("Provide price_cents, stock, or both.")
        return self
