"""Money columns are BIGINT. Values above the 32-bit range must round-trip exactly,
and values outside the accepted bounds must be a 422, never a database error."""
import pytest

from tests.helpers import checkout, new_cart, set_product


def test_prices_above_32_bits_round_trip_exactly(client):
    set_product(client, 4, price_cents=3_000_000_000)
    cart_id = new_cart(client, {4: 2})
    cart = client.get(f"/carts/{cart_id}").json()
    assert cart["subtotal_cents"] == cart["total_cents"] == 6_000_000_000
    r = checkout(client, cart_id, expected_total=6_000_000_000)
    assert r.status_code == 201, r.text
    order = r.json()
    assert order["items"][0]["unit_price_cents"] == 3_000_000_000
    assert order["items"][0]["line_total_cents"] == order["total_cents"] == 6_000_000_000
    assert client.get(f"/orders/{order['id']}").json() == order
    report = client.get("/admin/report").json()
    assert report["gross_revenue_cents"] == report["net_revenue_cents"] == 6_000_000_000


def test_largest_accepted_values_are_stored(client):
    assert set_product(client, 4, price_cents=2_147_483_648)["price_cents"] == 2_147_483_648
    product = set_product(client, 4, price_cents=1_000_000_000_000, stock=1_000_000_000)
    assert (product["price_cents"], product["stock"]) == (1_000_000_000_000, 1_000_000_000)


@pytest.mark.parametrize("body", [{"price_cents": 1_000_000_000_001},
                                  {"stock": 1_000_000_001}, {"stock": 3_000_000_000}])
def test_out_of_range_product_values_rejected(client, body):
    r = client.patch("/admin/products/4", json=body)
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_out_of_range_expected_total_rejected(client):
    cart_id = new_cart(client, {1: 1})
    r = client.post(f"/carts/{cart_id}/checkout", json={"expected_total_cents": 2**63},
                    headers={"Idempotency-Key": "k"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize("product_id", [0, 2**31, 99_999_999_999, 99_999_999_999_999_999_999])
def test_out_of_range_product_ids_rejected(client, product_id):
    cart_id = new_cart(client, {})
    for r in [client.put(f"/carts/{cart_id}/items/{product_id}", json={"quantity": 1}),
              client.delete(f"/carts/{cart_id}/items/{product_id}"),
              client.patch(f"/admin/products/{product_id}", json={"stock": 1})]:
        assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR", r.text
