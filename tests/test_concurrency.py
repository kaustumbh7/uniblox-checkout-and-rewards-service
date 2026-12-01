"""Real parallel HTTP requests against the live server and PostgreSQL.

Carts and expected totals are prepared one at a time; only the racing calls go
through run_parallel, which releases all threads at the same moment.

Tests that take `racers` run twice: against the in-process server alone, and with the
racing calls alternating between it and a second app process (see conftest.py)."""
import time
import uuid

from tests.helpers import (checkout, earn_coupon, new_cart, place_orders, run_parallel,
                           set_product, stock_of)


def test_concurrent_checkouts_never_oversell(client, racers):
    # Repeated for five rounds: the last units are contended only for a few milliseconds.
    for _ in range(5):
        set_product(client, 5, stock=3)
        carts = [new_cart(client, {5: 1}) for _ in range(12)]
        results = run_parallel([lambda i=i, c=c: checkout(racers[i % len(racers)], c,
                                                          expected_total=1999)
                                for i, c in enumerate(carts)])
        assert sorted(r.status_code for r in results) == [201] * 3 + [409] * 9
        assert {r.json()["error"]["code"] for r in results if r.status_code == 409} == {
            "INSUFFICIENT_STOCK"}
        assert stock_of(client, 5) == 0


def test_overlapping_multi_product_checkouts_do_not_deadlock(client):
    # Half the carts add product 1 then 2, the other half 2 then 1. Checkout locks
    # products by ascending id regardless, so none of these can deadlock.
    carts = []
    for i in range(20):
        order = [1, 2] if i % 2 == 0 else [2, 1]
        carts.append(new_cart(client, {order[0]: 1, order[1]: 1}))
    results = run_parallel([lambda c=c: checkout(client, c, expected_total=8999 + 2499)
                            for c in carts])
    assert [r.status_code for r in results] == [201] * 20
    assert stock_of(client, 1) == 50 - 20 and stock_of(client, 2) == 100 - 20


def test_parallel_retries_create_one_order(client, racers):
    cart_id = new_cart(client, {5: 2})
    key = "storm"
    results = run_parallel([lambda i=i: checkout(racers[i % len(racers)], cart_id, key=key,
                                                 expected_total=3998)
                            for i in range(10)])
    assert sorted(r.status_code for r in results) == [200] * 9 + [201]
    assert len({r.json()["id"] for r in results}) == 1
    assert stock_of(client, 5) == 1


def test_parallel_checkouts_of_one_cart_with_different_keys(client):
    cart_id = new_cart(client, {5: 1})
    # key=None: every call sends a fresh Idempotency-Key.
    results = run_parallel([lambda: checkout(client, cart_id, expected_total=1999)] * 6)
    assert sorted(r.status_code for r in results) == [201] + [409] * 5
    order_id = next(r.json()["id"] for r in results if r.status_code == 201)
    for r in results:
        if r.status_code == 409:
            assert r.json()["error"]["code"] == "CART_ALREADY_CHECKED_OUT"
            assert r.json()["error"]["details"]["order_id"] == order_id
    assert stock_of(client, 5) == 2


def test_two_checkouts_race_for_one_coupon(client):
    code = earn_coupon(client)
    a, b = new_cart(client, {1: 1}), new_cart(client, {3: 1})
    before = (stock_of(client, 1), stock_of(client, 3))
    ra, rb = run_parallel([lambda: checkout(client, a, coupon=code, expected_total=8100),
                           lambda: checkout(client, b, coupon=code, expected_total=4140)])
    assert sorted([ra.status_code, rb.status_code]) == [201, 409]
    loser = ra if ra.status_code == 409 else rb
    assert loser.json()["error"]["code"] == "COUPON_ALREADY_REDEEMED"
    winner_order = (ra if ra.status_code == 201 else rb).json()
    assert client.get("/admin/coupons").json()[0]["redeemed_order_id"] == winner_order["id"]
    after = (stock_of(client, 1), stock_of(client, 3))
    assert sum(before) - sum(after) == 1                           # the loser took no stock


def test_many_checkouts_race_for_one_coupon(client, racers):
    # Two requests rarely overlap inside the few milliseconds between reading the coupon
    # and committing, so this repeats the race with four carts at a time. Each cart holds
    # a different product, so they do not queue on product locks before reaching the coupon.
    discounted_totals = {1: 8100, 2: 2250, 3: 4140, 4: 29610}
    for _ in range(10):
        code = earn_coupon(client)
        carts = {p: new_cart(client, {p: 1}) for p in discounted_totals}
        before = {p: stock_of(client, p) for p in discounted_totals}
        results = run_parallel([lambda i=i, p=p: checkout(racers[i % len(racers)], carts[p],
                                                          coupon=code,
                                                          expected_total=discounted_totals[p])
                                for i, p in enumerate(discounted_totals)])
        assert sorted(r.status_code for r in results) == [201, 409, 409, 409]
        assert {r.json()["error"]["code"] for r in results if r.status_code == 409} == {
            "COUPON_ALREADY_REDEEMED"}
        winner = next(r.json() for r in results if r.status_code == 201)
        coupon = next(c for c in client.get("/admin/coupons").json() if c["code"] == code)
        assert coupon["redeemed_order_id"] == winner["id"]
        taken = sum(before[p] - stock_of(client, p) for p in discounted_totals)
        assert taken == 1                                          # the losers took no stock


def test_parallel_coupon_generation_yields_one_per_milestone(client, racers):
    # Repeated for five milestones: a single burst of eight calls does not always overlap.
    for round_number in range(1, 6):
        place_orders(client, 3)
        results = run_parallel([lambda i=i: racers[i % len(racers)].post("/admin/coupons")
                                for i in range(8)])
        assert sorted(r.status_code for r in results) == [201] + [409] * 7
        assert {r.json()["error"]["code"] for r in results if r.status_code == 409} == {
            "NO_ELIGIBLE_MILESTONE"}
        assert [c["milestone"] for c in client.get("/admin/coupons").json()] == [
            3 * i for i in range(1, round_number + 1)]


def test_cart_edit_racing_checkout_is_consistent(client):
    # A checkout for the quantity-1 total races a PUT that changes the quantity to 2.
    # Whichever takes the cart lock first wins; the other sees the result.
    orders_placed = 0
    for _ in range(20):
        cart_id = new_cart(client, {1: 1})
        co, put = run_parallel([
            lambda: checkout(client, cart_id, expected_total=8999),
            lambda: client.put(f"/carts/{cart_id}/items/1", json={"quantity": 2}),
        ])
        if co.status_code == 201:
            order = co.json()
            assert [i["quantity"] for i in order["items"]] == [1]
            assert order["total_cents"] == sum(i["line_total_cents"] for i in order["items"]) == 8999
            assert put.status_code == 409
            assert put.json()["error"]["code"] == "CART_ALREADY_CHECKED_OUT"
            orders_placed += 1
        else:
            assert put.status_code == 200
            assert co.status_code == 409 and co.json()["error"]["code"] == "PRICE_CHANGED"
            assert client.get(f"/carts/{cart_id}").json()["status"] == "OPEN"
    assert stock_of(client, 1) == 50 - orders_placed


def test_adding_a_product_does_not_wait_for_a_checkout_of_it(client):
    # Hold the product locks a checkout takes, inside an open transaction, while another
    # cart adds the same product. Inserting a cart_items row takes a FOR KEY SHARE lock on
    # the product through the foreign key; the checkout lock must not conflict with it.
    from app.db import transaction
    from app.quote import build_quote

    checking_out = new_cart(client, {1: 1})
    other = new_cart(client, {})
    with transaction() as s:
        build_quote(s, uuid.UUID(checking_out), None, for_checkout=True)
        started = time.monotonic()
        r = client.put(f"/carts/{other}/items/1", json={"quantity": 1})
        waited = time.monotonic() - started
    assert r.status_code == 200, r.text
    assert waited < 1
