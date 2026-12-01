import uuid

import pytest

from tests.helpers import checkout, new_cart, set_product, stock_of


def test_checkout_creates_order_and_takes_stock(client):
    cart_id = new_cart(client, {1: 2, 5: 1})
    r = checkout(client, cart_id)
    assert r.status_code == 201
    order = r.json()
    assert order["subtotal_cents"] == 2 * 8999 + 1999 == order["total_cents"]
    assert order["cart_id"] == cart_id and order["discount_cents"] == 0
    assert [(i["product_id"], i["quantity"], i["line_total_cents"]) for i in order["items"]] == [
        (1, 2, 17998), (5, 1, 1999)]
    assert client.get(f"/orders/{order['id']}").json() == order
    assert stock_of(client, 1) == 48 and stock_of(client, 5) == 2
    assert client.get(f"/carts/{cart_id}").json()["status"] == "CHECKED_OUT"


def test_retry_with_same_key_returns_same_order(client):
    cart_id = new_cart(client, {5: 1})
    key = "retry-1"
    first = checkout(client, cart_id, key=key, expected_total=1999)
    second = checkout(client, cart_id, key=key, expected_total=1999)
    assert (first.status_code, second.status_code) == (201, 200)
    assert second.json() == first.json() and second.headers["Idempotent-Replayed"] == "true"
    assert "Idempotent-Replayed" not in first.headers
    assert stock_of(client, 5) == 2


def test_same_key_different_body_is_rejected(client):
    cart_id = new_cart(client, {5: 1})
    assert checkout(client, cart_id, key="k1", expected_total=1999).status_code == 201
    r = checkout(client, cart_id, key="k1", expected_total=1)
    assert r.status_code == 422 and r.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert stock_of(client, 5) == 2


def test_different_key_on_checked_out_cart(client):
    cart_id = new_cart(client, {5: 1})
    order = checkout(client, cart_id, key="k1").json()
    r = checkout(client, cart_id, key="k2", expected_total=1999)
    assert r.status_code == 409 and r.json()["error"]["code"] == "CART_ALREADY_CHECKED_OUT"
    assert r.json()["error"]["details"]["order_id"] == order["id"]
    assert stock_of(client, 5) == 2


def test_checked_out_cart_cannot_be_modified(client):
    cart_id = new_cart(client, {5: 1})
    assert checkout(client, cart_id).status_code == 201
    for r in [client.put(f"/carts/{cart_id}/items/1", json={"quantity": 1}),
              client.delete(f"/carts/{cart_id}/items/5")]:
        assert r.status_code == 409 and r.json()["error"]["code"] == "CART_ALREADY_CHECKED_OUT"
    assert [i["product_id"] for i in client.get(f"/carts/{cart_id}").json()["items"]] == [5]


def test_empty_cart(client):
    cart_id = new_cart(client, {})
    r = checkout(client, cart_id, expected_total=0)
    assert r.status_code == 422 and r.json()["error"]["code"] == "CART_EMPTY"
    # Spec §8 checks emptiness before the coupon, so an empty cart is reported as empty.
    r = checkout(client, cart_id, coupon="NO-SUCH-CODE", expected_total=0)
    assert r.json()["error"]["code"] == "CART_EMPTY"


def test_insufficient_stock_fails_whole_checkout(client):
    cart_id = new_cart(client, {1: 1, 5: 3})
    set_product(client, 5, stock=2)
    r = checkout(client, cart_id, key="k", expected_total=8999 + 3 * 1999)
    assert r.status_code == 409 and r.json()["error"]["code"] == "INSUFFICIENT_STOCK"
    assert r.json()["error"]["details"]["items"] == [
        {"product_id": 5, "name": "Limited Edition Desk Mat", "requested": 3, "available": 2}]
    assert stock_of(client, 1) == 50 and stock_of(client, 5) == 2      # nothing taken
    assert client.get(f"/carts/{cart_id}").json()["status"] == "OPEN"
    set_product(client, 5, stock=3)                                    # same key works once stock returns
    assert checkout(client, cart_id, key="k", expected_total=8999 + 3 * 1999).status_code == 201


def test_insufficient_stock_lists_every_short_line(client):
    cart_id = new_cart(client, {4: 2, 5: 3})
    set_product(client, 4, stock=0)
    set_product(client, 5, stock=1)
    r = checkout(client, cart_id, expected_total=2 * 32900 + 3 * 1999)
    assert [(i["product_id"], i["available"]) for i in r.json()["error"]["details"]["items"]] == [
        (4, 0), (5, 1)]


def test_price_change_requires_confirmation(client):
    cart_id = new_cart(client, {1: 1})
    set_product(client, 1, price_cents=9999)
    r = checkout(client, cart_id, expected_total=8999)
    assert r.status_code == 409 and r.json()["error"]["code"] == "PRICE_CHANGED"
    assert r.json()["error"]["details"]["expected_total_cents"] == 8999
    assert r.json()["error"]["details"]["current"]["total_cents"] == 9999
    assert stock_of(client, 1) == 50
    assert client.get(f"/carts/{cart_id}").json()["status"] == "OPEN"
    assert checkout(client, cart_id, expected_total=9999).status_code == 201


def test_order_is_a_snapshot(client):
    order = checkout(client, new_cart(client, {1: 1})).json()
    set_product(client, 1, price_cents=1, stock=0)
    assert client.get(f"/orders/{order['id']}").json() == order


@pytest.mark.parametrize("headers", [{}, {"Idempotency-Key": ""}, {"Idempotency-Key": "k" * 256}])
def test_idempotency_key_required(client, headers):
    cart_id = new_cart(client, {5: 1})
    r = client.post(f"/carts/{cart_id}/checkout", json={"expected_total_cents": 1999},
                    headers=headers)
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"
    assert client.get(f"/carts/{cart_id}").json()["status"] == "OPEN"
    assert stock_of(client, 5) == 3


@pytest.mark.parametrize("body", [{}, {"expected_total_cents": -1}, {"expected_total_cents": "100"},
                                  {"expected_total_cents": 100.0}, {"expected_total_cents": True},
                                  {"expected_total_cents": 100, "coupon_code": ""}])
def test_invalid_checkout_body(client, body):
    cart_id = new_cart(client, {5: 1})
    r = client.post(f"/carts/{cart_id}/checkout", json=body, headers={"Idempotency-Key": "k"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"
    assert stock_of(client, 5) == 3


def test_checkout_unknown_cart(client):
    r = checkout(client, str(uuid.uuid4()), expected_total=0)
    assert r.status_code == 404 and r.json()["error"]["code"] == "CART_NOT_FOUND"


def test_unknown_or_malformed_order_id(client):
    r = client.get(f"/orders/{uuid.uuid4()}")
    assert r.status_code == 404 and r.json()["error"]["code"] == "ORDER_NOT_FOUND"
    r = client.get("/orders/123")
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"
