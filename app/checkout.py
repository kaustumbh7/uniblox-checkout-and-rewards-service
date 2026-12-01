import uuid
from typing import Annotated

from fastapi import APIRouter, Header
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.carts import cart_response, lock_cart
from app.db import transaction
from app.errors import ApiError
from app.models import Cart, CartItem, Order, OrderItem, Product
from app.quote import build_quote, normalize_coupon_code
from app.schemas import CheckoutRequest

router = APIRouter(tags=["shop"])


def order_response(order: Order) -> dict:
    return {
        "id": str(order.id),
        "cart_id": str(order.cart_id),
        "items": [{"product_id": item.product_id, "product_name": item.product_name,
                   "unit_price_cents": item.unit_price_cents, "quantity": item.quantity,
                   "line_total_cents": item.line_total_cents}
                  for item in order.items],
        "subtotal_cents": order.subtotal_cents,
        "coupon_code": order.coupon_code,
        "discount_percent": order.discount_percent,
        "discount_cents": order.discount_cents,
        "total_cents": order.total_cents,
        "created_at": order.created_at.isoformat(),
    }


@router.post("/carts/{cart_id}/checkout", status_code=201)
def checkout(cart_id: uuid.UUID, body: CheckoutRequest,
             idempotency_key: Annotated[str, Header(alias="Idempotency-Key",
                                                    min_length=1, max_length=255)]):
    """Place the order. Everything below runs in one transaction: any error rolls it
    all back, so a failed checkout takes no stock, uses no coupon and writes no order."""
    coupon_code = normalize_coupon_code(body.coupon_code) if body.coupon_code is not None else None
    with transaction() as s:
        # Locks are always taken in the same order: cart, then products by ascending id,
        # then coupon (the last two inside build_quote).
        cart = lock_cart(s, cart_id)
        if cart.status == "CHECKED_OUT":
            result = replay_order(s, cart, idempotency_key, coupon_code, body.expected_total_cents)
            status, headers = 200, {"Idempotent-Replayed": "true"}
        else:
            result = place_order(s, cart, idempotency_key, coupon_code, body.expected_total_cents)
            status, headers = 201, {}
    # Reached only after the commit succeeded.
    return JSONResponse(result, status_code=status, headers=headers)


def replay_order(s: Session, cart: Cart, key: str, coupon_code: str | None,
                 expected_total_cents: int) -> dict:
    """The cart already has an order. Return it if this is a retry of the same request."""
    order = s.scalars(select(Order).where(Order.cart_id == cart.id)).one()
    if order.idempotency_key != key:
        raise ApiError(409, "CART_ALREADY_CHECKED_OUT", "This cart has already been checked out.",
                       {"order_id": str(order.id)})
    if (order.coupon_code, order.expected_total_cents) != (coupon_code, expected_total_cents):
        raise ApiError(422, "IDEMPOTENCY_KEY_REUSED",
                       "This Idempotency-Key was already used with a different request body.")
    return order_response(order)


def place_order(s: Session, cart: Cart, key: str, coupon_code: str | None,
                expected_total_cents: int) -> dict:
    item_count = s.scalar(select(func.count()).where(CartItem.cart_id == cart.id))
    if item_count == 0:
        raise ApiError(422, "CART_EMPTY", "The cart has no items.")

    quote = build_quote(s, cart.id, coupon_code, for_checkout=True)
    if quote.total_cents != expected_total_cents:
        raise ApiError(409, "PRICE_CHANGED",
                       "The total has changed. Check the new total and retry with it.",
                       {"expected_total_cents": expected_total_cents,
                        "current": cart_response(cart, quote)})

    order = Order(
        id=uuid.uuid4(), cart_id=cart.id, idempotency_key=key,
        coupon_code=quote.coupon.code if quote.coupon else None,
        discount_percent=quote.discount_percent, expected_total_cents=expected_total_cents,
        subtotal_cents=quote.subtotal_cents, discount_cents=quote.discount_cents,
        total_cents=quote.total_cents,
        items=[OrderItem(product_id=line.product_id, product_name=line.name,
                         unit_price_cents=line.unit_price_cents, quantity=line.quantity,
                         line_total_cents=line.line_total_cents)
               for line in quote.lines],
    )
    s.add(order)
    s.flush()  # insert the order now; the coupon row below points at its id

    for line in quote.lines:
        # A relative update (stock = stock - n) on the row locked in build_quote. If that
        # lock were ever missing, ck_products_stock_non_negative would reject this
        # statement instead of letting stock be oversold.
        s.execute(update(Product)
                  .where(Product.id == line.product_id)
                  .values(stock=Product.stock - line.quantity))

    if quote.coupon is not None:
        quote.coupon.status = "REDEEMED"
        quote.coupon.redeemed_order_id = order.id
        quote.coupon.redeemed_at = func.now()

    cart.status = "CHECKED_OUT"
    s.flush()
    return order_response(order)


@router.get("/orders/{order_id}")
def get_order(order_id: uuid.UUID):
    with transaction() as s:
        order = s.get(Order, order_id)
        if order is None:
            raise ApiError(404, "ORDER_NOT_FOUND", f"Order {order_id} does not exist.")
        result = order_response(order)
    return result
