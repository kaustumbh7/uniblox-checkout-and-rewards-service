import secrets

from fastapi import APIRouter
from sqlalchemy import func, select

from app.config import settings
from app.db import transaction
from app.errors import ApiError
from app.models import Coupon, Order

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
