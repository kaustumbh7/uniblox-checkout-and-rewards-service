"""Request bodies. StrictInt rejects "2", 2.5 and true instead of coercing them;
extra="forbid" rejects misspelled fields instead of ignoring them."""
from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator


class ItemQuantity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quantity: StrictInt = Field(ge=1, le=1000)


class CheckoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_total_cents: StrictInt = Field(ge=0)
    coupon_code: str | None = Field(default=None, min_length=1, max_length=64)


class ProductUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    price_cents: StrictInt | None = Field(default=None, gt=0)
    stock: StrictInt | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def at_least_one_field(self):
        if self.price_cents is None and self.stock is None:
            raise ValueError("Provide price_cents, stock, or both.")
        return self
