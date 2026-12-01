import pytest


def test_seeded_products(client):
    products = client.get("/products").json()
    assert len(products) == 5
    assert products[4] == {"id": 5, "name": "Limited Edition Desk Mat",
                           "price_cents": 1999, "stock": 3}


def test_patch_product_changes_price_and_stock(client):
    r = client.patch("/admin/products/1", json={"price_cents": 9500, "stock": 7})
    assert r.status_code == 200 and r.json()["price_cents"] == 9500 and r.json()["stock"] == 7
    assert client.get("/products").json()[0]["price_cents"] == 9500


@pytest.mark.parametrize("body", [{}, {"price_cents": 0}, {"stock": -1},
                                  {"price_cents": "100"}, {"price_cents": 10.5}])
def test_patch_product_rejects_invalid(client, body):
    r = client.patch("/admin/products/1", json=body)
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_patch_unknown_product(client):
    r = client.patch("/admin/products/999", json={"stock": 1})
    assert r.status_code == 404 and r.json()["error"]["code"] == "PRODUCT_NOT_FOUND"
