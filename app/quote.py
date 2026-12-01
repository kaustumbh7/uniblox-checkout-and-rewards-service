"""Prices a cart. The cart view and checkout both call build_quote, so the total a
customer is shown and the total checkout charges come from the same code."""
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import ApiError
from app.models import CartItem, Coupon, Product
from app.money import discount_cents


@dataclass(frozen=True)
class QuoteLine:
    product_id: int
    name: str
    unit_price_cents: int
    quantity: int
    line_total_cents: int
    available_stock: int


@dataclass(frozen=True)
class Quote:
    lines: list[QuoteLine]
    subtotal_cents: int
    coupon: Coupon | None
    discount_percent: int | None
    discount_cents: int
    total_cents: int


def normalize_coupon_code(raw: str) -> str:
    return raw.strip().upper()


def build_quote(session: Session, cart_id: uuid.UUID, coupon_code: str | None, *,
                for_checkout: bool) -> Quote:
    """Price the cart at current prices.

    With for_checkout=True this also locks the product rows and the coupon row
    (in that order), and refuses a cart that asks for more than is in stock.
    It never writes anything.
    """
    query = (select(CartItem, Product)
             .join(Product, Product.id == CartItem.product_id)
             .where(CartItem.cart_id == cart_id)
             .order_by(Product.id))
    if for_checkout:
        # Lock the products in ascending id order. Every checkout locks in this same
        # order, so two checkouts that share products queue up instead of deadlocking.
        # The rows returned are the latest committed versions, so the stock read below
        # cannot change until this transaction ends.
        # key_share=True makes this FOR NO KEY UPDATE rather than FOR UPDATE. It still
        # blocks other checkouts and any stock or price update of these rows, but not the
        # FOR KEY SHARE lock that adding the product to some other cart takes through
        # the cart_items foreign key, so cart edits do not queue behind checkouts.
        query = query.with_for_update(of=Product, key_share=True)

    lines = [
        QuoteLine(product_id=product.id, name=product.name,
                  unit_price_cents=product.price_cents, quantity=item.quantity,
                  line_total_cents=product.price_cents * item.quantity,
                  available_stock=product.stock)
        for item, product in session.execute(query).all()
    ]

    if for_checkout:
        short = [{"product_id": line.product_id, "name": line.name,
                  "requested": line.quantity, "available": line.available_stock}
                 for line in lines if line.quantity > line.available_stock]
        if short:
            raise ApiError(409, "INSUFFICIENT_STOCK",
                           "Some items do not have enough stock.", {"items": short})

    coupon = None
    if coupon_code is not None:
        code = normalize_coupon_code(coupon_code)
        coupon_query = select(Coupon).where(Coupon.code == code)
        if for_checkout:
            # Lock the coupon last. A second checkout using the same coupon waits here,
            # then sees status REDEEMED once the first one commits.
            coupon_query = coupon_query.with_for_update()
        coupon = session.scalars(coupon_query).one_or_none()
        if coupon is None:
            raise ApiError(422, "COUPON_NOT_FOUND", f"Coupon {code} does not exist.")
        if coupon.status == "REDEEMED":
            raise ApiError(409, "COUPON_ALREADY_REDEEMED", f"Coupon {code} has already been used.")

    subtotal = sum(line.line_total_cents for line in lines)
    discount = discount_cents(subtotal, coupon.discount_percent) if coupon else 0
    return Quote(lines=lines, subtotal_cents=subtotal, coupon=coupon,
                 discount_percent=coupon.discount_percent if coupon else None,
                 discount_cents=discount, total_cents=subtotal - discount)
