import pytest

from app.admin import next_unrewarded_milestone
from tests.helpers import checkout, earn_coupon, new_cart, place_orders, set_product, stock_of


@pytest.mark.parametrize("orders,n,rewarded,expected", [
    (0, 5, set(), None), (4, 5, set(), None), (5, 5, set(), 5), (5, 5, {5}, None),
    (12, 5, set(), 5), (12, 5, {5}, 10), (12, 5, {5, 10}, None), (12, 5, {10}, 5),
    (3, 1, {1, 2}, 3),
])
def test_next_unrewarded_milestone(orders, n, rewarded, expected):
    assert next_unrewarded_milestone(orders, n, rewarded) == expected


def test_no_coupon_before_the_nth_order(client):
    place_orders(client, 2)
    r = client.post("/admin/coupons")
    assert r.status_code == 409 and r.json()["error"]["code"] == "NO_ELIGIBLE_MILESTONE"
    assert r.json()["error"]["details"] == {"orders_placed": 2, "every_nth_order": 3,
                                            "next_milestone": 3}
    assert client.get("/admin/coupons").json() == []


def test_one_coupon_per_milestone(client):
    place_orders(client, 3)
    first = client.post("/admin/coupons")
    assert first.status_code == 201 and first.json()["milestone"] == 3
    assert first.json()["discount_percent"] == 10 and first.json()["status"] == "AVAILABLE"
    assert first.json()["code"].startswith("SAVE10-") and first.json()["redeemed_order_id"] is None
    second = client.post("/admin/coupons")
    assert second.status_code == 409
    assert second.json()["error"]["details"]["next_milestone"] == 6


def test_skipped_milestones_are_filled_one_per_call(client):
    place_orders(client, 7)
    assert client.post("/admin/coupons").json()["milestone"] == 3
    assert client.post("/admin/coupons").json()["milestone"] == 6
    assert client.post("/admin/coupons").status_code == 409
    assert [c["milestone"] for c in client.get("/admin/coupons").json()] == [3, 6]


def test_coupon_discount_applied_and_redeemed_once(client):
    code = earn_coupon(client)
    cart_id = new_cart(client, {5: 1})                          # 1999 → discount 199 → total 1800
    preview = client.get(f"/carts/{cart_id}", params={"coupon_code": code}).json()
    assert (preview["discount_cents"], preview["total_cents"]) == (199, 1800)
    order = checkout(client, cart_id, coupon=code, expected_total=1800).json()
    assert (order["coupon_code"], order["discount_percent"], order["discount_cents"],
            order["total_cents"]) == (code, 10, 199, 1800)
    coupon = client.get("/admin/coupons").json()[0]
    assert coupon["status"] == "REDEEMED" and coupon["redeemed_order_id"] == order["id"]
    assert coupon["redeemed_at"] is not None
    r = checkout(client, new_cart(client, {1: 1}), coupon=code, expected_total=8100)
    assert r.status_code == 409 and r.json()["error"]["code"] == "COUPON_ALREADY_REDEEMED"


def test_cart_preview_reports_bad_coupons(client):
    code = earn_coupon(client)
    checkout(client, new_cart(client, {1: 1}), coupon=code)
    cart_id = new_cart(client, {1: 1})
    r = client.get(f"/carts/{cart_id}", params={"coupon_code": code})
    assert r.status_code == 409 and r.json()["error"]["code"] == "COUPON_ALREADY_REDEEMED"
    r = client.get(f"/carts/{cart_id}", params={"coupon_code": "NOPE"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "COUPON_NOT_FOUND"
    r = client.get(f"/carts/{cart_id}", params={"coupon_code": ""})
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_unknown_coupon_fails_checkout(client):
    cart_id = new_cart(client, {5: 1})
    r = checkout(client, cart_id, coupon="SAVE10-DOESNOTEXIST", expected_total=1999)
    assert r.status_code == 422 and r.json()["error"]["code"] == "COUPON_NOT_FOUND"
    assert client.get(f"/carts/{cart_id}").json()["status"] == "OPEN"
    assert stock_of(client, 5) == 3


def test_coupon_code_is_normalised(client):
    code = earn_coupon(client)
    r = checkout(client, new_cart(client, {5: 1}), coupon=f"  {code.lower()} ", expected_total=1800)
    assert r.status_code == 201 and r.json()["coupon_code"] == code


def test_failed_checkout_does_not_consume_coupon(client):
    code = earn_coupon(client)
    cart_id = new_cart(client, {5: 3})
    set_product(client, 5, stock=1)
    r = checkout(client, cart_id, coupon=code, expected_total=5398)
    assert r.json()["error"]["code"] == "INSUFFICIENT_STOCK"
    assert client.get("/admin/coupons").json()[0]["status"] == "AVAILABLE"
    assert checkout(client, new_cart(client, {1: 1}), coupon=code, expected_total=8100).status_code == 201


def test_price_mismatch_does_not_consume_coupon(client):
    code = earn_coupon(client)
    r = checkout(client, new_cart(client, {1: 1}), coupon=code, expected_total=8999)
    assert r.status_code == 409 and r.json()["error"]["code"] == "PRICE_CHANGED"
    assert r.json()["error"]["details"]["current"]["total_cents"] == 8100
    coupon = client.get("/admin/coupons").json()[0]
    assert coupon["status"] == "AVAILABLE" and coupon["redeemed_order_id"] is None


def test_coupon_order_counts_towards_next_milestone(client):
    code = earn_coupon(client)                                  # 3 orders, milestone 3
    place_orders(client, 2)
    assert checkout(client, new_cart(client, {1: 1}), coupon=code).status_code == 201
    r = client.post("/admin/coupons")
    assert r.status_code == 201 and r.json()["milestone"] == 6


def test_whitespace_only_coupon_code_is_invalid(client):
    cart_id = new_cart(client, {5: 1})
    r = client.get(f"/carts/{cart_id}", params={"coupon_code": "   "})
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"
    r = client.post(f"/carts/{cart_id}/checkout",
                    json={"expected_total_cents": 1999, "coupon_code": "   "},
                    headers={"Idempotency-Key": "k"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"
    assert stock_of(client, 5) == 3


def test_replay_matches_coupon_code_after_normalising(client):
    code = earn_coupon(client)
    cart_id = new_cart(client, {5: 1})
    first = checkout(client, cart_id, key="k", coupon=code, expected_total=1800)
    second = checkout(client, cart_id, key="k", coupon=f"  {code.lower()} ", expected_total=1800)
    assert (first.status_code, second.status_code) == (201, 200)
    assert second.json() == first.json() and second.headers["Idempotent-Replayed"] == "true"


def test_retry_of_coupon_checkout_replays(client):
    code = earn_coupon(client)
    cart_id = new_cart(client, {5: 1})
    first = checkout(client, cart_id, key="k", coupon=code, expected_total=1800)
    second = checkout(client, cart_id, key="k", coupon=code, expected_total=1800)
    assert (first.status_code, second.status_code) == (201, 200)
    assert second.json() == first.json()
