import uuid

import pytest

from tests.helpers import new_cart, set_product


def test_create_cart(client):
    r = client.post("/carts")
    assert r.status_code == 201
    assert r.json()["status"] == "OPEN" and r.json()["items"] == []


def test_cart_totals(client):
    cart_id = new_cart(client, {1: 2, 2: 1})
    cart = client.get(f"/carts/{cart_id}").json()
    assert [i["line_total_cents"] for i in cart["items"]] == [17998, 2499]
    assert cart["subtotal_cents"] == 20497 == cart["total_cents"] and cart["discount_cents"] == 0


def test_put_sets_quantity_so_a_retry_does_not_double(client):
    cart_id = new_cart(client, {})
    for _ in range(3):
        r = client.put(f"/carts/{cart_id}/items/1", json={"quantity": 2})
    assert r.status_code == 200
    assert r.json()["items"][0]["quantity"] == 2


def test_change_and_remove(client):
    cart_id = new_cart(client, {1: 2})
    r = client.put(f"/carts/{cart_id}/items/1", json={"quantity": 5})
    assert r.json()["items"][0]["quantity"] == 5
    assert client.delete(f"/carts/{cart_id}/items/1").status_code == 204
    assert client.get(f"/carts/{cart_id}").json()["items"] == []
    assert client.delete(f"/carts/{cart_id}/items/1").status_code == 204


@pytest.mark.parametrize("quantity", [0, -1, 1001, "2", 2.5, True, None])
def test_invalid_quantity_rejected(client, quantity):
    cart_id = new_cart(client, {})
    r = client.put(f"/carts/{cart_id}/items/1", json={"quantity": quantity})
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"
    assert client.get(f"/carts/{cart_id}").json()["items"] == []


def test_unknown_product_rejected(client):
    cart_id = new_cart(client, {})
    r = client.put(f"/carts/{cart_id}/items/999", json={"quantity": 1})
    assert r.status_code == 404 and r.json()["error"]["code"] == "PRODUCT_NOT_FOUND"
    assert client.get(f"/carts/{cart_id}").json()["items"] == []


def test_quantity_above_stock_rejected(client):
    cart_id = new_cart(client, {})
    r = client.put(f"/carts/{cart_id}/items/5", json={"quantity": 4})
    assert r.status_code == 409 and r.json()["error"]["code"] == "INSUFFICIENT_STOCK"
    assert r.json()["error"]["details"]["items"] == [
        {"product_id": 5, "name": "Limited Edition Desk Mat", "requested": 4, "available": 3}]
    assert client.get(f"/carts/{cart_id}").json()["items"] == []


def test_unknown_cart(client):
    missing = uuid.uuid4()
    for r in [client.get(f"/carts/{missing}"),
              client.put(f"/carts/{missing}/items/1", json={"quantity": 1}),
              client.delete(f"/carts/{missing}/items/1")]:
        assert r.status_code == 404 and r.json()["error"]["code"] == "CART_NOT_FOUND"


def test_malformed_ids(client):
    cart_id = new_cart(client, {})
    for r in [client.get("/carts/not-a-uuid"),
              client.put(f"/carts/{cart_id}/items/abc", json={"quantity": 1})]:
        assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_cart_shows_live_price_and_stock(client):
    cart_id = new_cart(client, {5: 3})
    set_product(client, 5, price_cents=2500, stock=1)
    r = client.get(f"/carts/{cart_id}")
    assert r.status_code == 200
    item = r.json()["items"][0]
    assert item["unit_price_cents"] == 2500 and item["available_stock"] == 1 and item["in_stock"] is False


def test_cart_still_viewable_when_stock_drops_to_zero(client):
    cart_id = new_cart(client, {5: 1})
    set_product(client, 5, stock=0)
    r = client.get(f"/carts/{cart_id}")
    assert r.status_code == 200 and r.json()["items"][0]["in_stock"] is False
