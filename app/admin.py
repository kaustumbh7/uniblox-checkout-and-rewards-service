import secrets

from fastapi import APIRouter
from sqlalchemy import BigInteger, cast, func, select

from app.checkout import order_response
from app.config import settings
from app.db import snapshot, transaction
from app.errors import ApiError
from app.models import Coupon, Order, OrderItem, Product

router = APIRouter(tags=["admin"])

# Key for the advisory lock that serialises coupon generation. Any fixed number works,
# as long as nothing else in the database uses the same one.
COUPON_GENERATION_LOCK_KEY = 4242


def next_unrewarded_milestone(orders_placed: int, n: int, rewarded: set[int]) -> int | None:
    """The smallest milestone (n, 2n, 3n, ...) already reached that has no coupon yet."""
    for milestone in range(n, orders_placed + 1, n):
        if milestone not in rewarded:
            return milestone
    return None


def next_milestone_after(orders_placed: int, n: int) -> int:
    return (orders_placed // n + 1) * n


def coupon_response(coupon: Coupon) -> dict:
    return {
        "code": coupon.code,
        "milestone": coupon.milestone,
        "discount_percent": coupon.discount_percent,
        "status": coupon.status,
        "redeemed_order_id": str(coupon.redeemed_order_id) if coupon.redeemed_order_id else None,
        "created_at": coupon.created_at.isoformat(),
        "redeemed_at": coupon.redeemed_at.isoformat() if coupon.redeemed_at else None,
    }


@router.post("/admin/coupons", status_code=201)
def generate_coupon():
    """Create one coupon for the earliest milestone reached that has none."""
    n = settings.reward_every_nth_order
    percent = settings.reward_discount_percent
    with transaction() as s:
        # Only one generation runs at a time, across every app instance. The lock is
        # transaction-scoped, so it is released automatically at commit or rollback.
        # uq_coupons_milestone is the backstop if this were ever removed.
        s.execute(select(func.pg_advisory_xact_lock(COUPON_GENERATION_LOCK_KEY)))
        orders_placed = s.scalar(select(func.count()).select_from(Order))
        rewarded = set(s.scalars(select(Coupon.milestone)))
        milestone = next_unrewarded_milestone(orders_placed, n, rewarded)
        if milestone is None:
            raise ApiError(409, "NO_ELIGIBLE_MILESTONE",
                           "Every milestone reached so far already has a coupon.",
                           {"orders_placed": orders_placed, "every_nth_order": n,
                            "next_milestone": next_milestone_after(orders_placed, n)})
        coupon = Coupon(code=f"SAVE{percent}-{secrets.token_hex(6).upper()}",
                        milestone=milestone, discount_percent=percent, status="AVAILABLE")
        s.add(coupon)
        s.flush()
        result = coupon_response(coupon)
    return result


@router.get("/admin/coupons")
def list_coupons():
    with transaction() as s:
        result = [coupon_response(c)
                  for c in s.scalars(select(Coupon).order_by(Coupon.milestone))]
    return result


@router.get("/admin/orders")
def list_orders():
    with transaction() as s:
        result = [order_response(o)
                  for o in s.scalars(select(Order).order_by(Order.created_at, Order.id))]
    return result


def sum_cents(column):
    # SUM over a BIGINT column is NUMERIC in PostgreSQL, which Python reads as Decimal.
    # Cast it back to BIGINT so money stays an int; COALESCE makes an empty sum 0, not null.
    return cast(func.coalesce(func.sum(column), 0), BigInteger)


@router.get("/admin/report")
def report():
    """Derived from orders and coupons on every call; nothing is stored or cached."""
    n = settings.reward_every_nth_order
    # One REPEATABLE READ snapshot: every query below sees the same set of committed
    # orders and coupons, even while checkouts are committing.
    with snapshot() as s:
        total_orders, gross, discount, net = s.execute(
            select(func.count(), sum_cents(Order.subtotal_cents),
                   sum_cents(Order.discount_cents), sum_cents(Order.total_cents))
        ).one()
        items_sold = s.execute(
            select(OrderItem.product_id, Product.name, func.sum(OrderItem.quantity))
            .join(Product, Product.id == OrderItem.product_id)
            .group_by(OrderItem.product_id, Product.name)
            .order_by(OrderItem.product_id)
        ).all()
        coupons_by_status = dict(s.execute(select(Coupon.status, func.count())
                                           .group_by(Coupon.status)).all())
        rewarded = set(s.scalars(select(Coupon.milestone)))

    return {
        "total_orders": total_orders,
        "items_sold": [{"product_id": product_id, "product_name": name, "quantity": quantity}
                       for product_id, name, quantity in items_sold],
        "gross_revenue_cents": gross,
        "total_discount_cents": discount,
        "net_revenue_cents": net,
        "coupons": {"generated": sum(coupons_by_status.values()),
                    "available": coupons_by_status.get("AVAILABLE", 0),
                    "redeemed": coupons_by_status.get("REDEEMED", 0)},
        "reward": {"every_nth_order": n,
                   "discount_percent": settings.reward_discount_percent,
                   "next_milestone": next_milestone_after(total_orders, n),
                   "coupon_eligible_now": next_unrewarded_milestone(total_orders, n, rewarded)
                   is not None},
    }
