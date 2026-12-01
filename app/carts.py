import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Response
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.db import transaction
from app.errors import ApiError
from app.models import Cart, CartItem, Product
from app.quote import Quote, build_quote
from app.schemas import CouponCode, ItemQuantity, ProductId

router = APIRouter(tags=["shop"])


def lock_cart(session: Session, cart_id: uuid.UUID) -> Cart:
    # SELECT ... FOR UPDATE on the cart row. Every write to a cart, and every checkout,
    # takes this lock first, so they run one at a time per cart.
    cart = session.get(Cart, cart_id, with_for_update=True)
    if cart is None:
        raise ApiError(404, "CART_NOT_FOUND", f"Cart {cart_id} does not exist.")
    return cart


def require_open(cart: Cart) -> None:
    if cart.status == "CHECKED_OUT":
        raise ApiError(409, "CART_ALREADY_CHECKED_OUT", "This cart has already been checked out.")


def cart_response(cart: Cart, quote: Quote) -> dict:
    return {
        "id": str(cart.id),
        "status": cart.status,
        "items": [{"product_id": line.product_id, "name": line.name,
                   "unit_price_cents": line.unit_price_cents, "quantity": line.quantity,
                   "line_total_cents": line.line_total_cents,
                   "available_stock": line.available_stock,
                   "in_stock": line.quantity <= line.available_stock}
                  for line in quote.lines],
        "subtotal_cents": quote.subtotal_cents,
        "coupon_code": quote.coupon.code if quote.coupon else None,
        "discount_percent": quote.discount_percent,
        "discount_cents": quote.discount_cents,
        "total_cents": quote.total_cents,
    }


@router.post("/carts", status_code=201)
def create_cart():
    with transaction() as s:
        cart = Cart(id=uuid.uuid4(), status="OPEN")
        s.add(cart)
        result = cart_response(cart, build_quote(s, cart.id, None, for_checkout=False))
    return result


@router.get("/carts/{cart_id}")
def get_cart(cart_id: uuid.UUID, coupon_code: Annotated[CouponCode | None, Query()] = None):
    """Live prices and stock. A coupon_code previews the discount; nothing is reserved."""
    with transaction() as s:
        cart = s.get(Cart, cart_id)
        if cart is None:
            raise ApiError(404, "CART_NOT_FOUND", f"Cart {cart_id} does not exist.")
        result = cart_response(cart, build_quote(s, cart.id, coupon_code, for_checkout=False))
    return result


@router.put("/carts/{cart_id}/items/{product_id}")
def set_item(cart_id: uuid.UUID, product_id: ProductId, body: ItemQuantity):
    """Set (not add to) the quantity, so a retried request leaves the same cart."""
    with transaction() as s:
        cart = lock_cart(s, cart_id)
        require_open(cart)
        product = s.get(Product, product_id)
        if product is None:
            raise ApiError(404, "PRODUCT_NOT_FOUND", f"Product {product_id} does not exist.")
        # A courtesy check only: nothing is reserved. Checkout checks stock again under lock.
        if body.quantity > product.stock:
            raise ApiError(409, "INSUFFICIENT_STOCK", "Not enough stock for this quantity.",
                           {"items": [{"product_id": product.id, "name": product.name,
                                       "requested": body.quantity, "available": product.stock}]})
        item = s.get(CartItem, (cart.id, product.id))
        if item is None:
            s.add(CartItem(cart_id=cart.id, product_id=product.id, quantity=body.quantity))
        else:
            item.quantity = body.quantity
        result = cart_response(cart, build_quote(s, cart.id, None, for_checkout=False))
    return result


@router.delete("/carts/{cart_id}/items/{product_id}", status_code=204)
def remove_item(cart_id: uuid.UUID, product_id: ProductId):
    """Removing an item that is not in the cart also succeeds."""
    with transaction() as s:
        cart = lock_cart(s, cart_id)
        require_open(cart)
        s.execute(delete(CartItem).where(CartItem.cart_id == cart.id,
                                         CartItem.product_id == product_id))
    return Response(status_code=204)
