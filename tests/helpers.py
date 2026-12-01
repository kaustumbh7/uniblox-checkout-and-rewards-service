import threading
import uuid
from typing import Callable, TypeVar

import httpx

T = TypeVar("T")


def run_parallel(calls: list[Callable[[], T]]) -> list[T]:
    """Run every call on its own thread, all released at the same moment."""
    barrier = threading.Barrier(len(calls))
    results: list = [None] * len(calls)
    errors: list = []

    def worker(index: int, call: Callable[[], T]) -> None:
        barrier.wait()
        try:
            results[index] = call()
        except Exception as exc:  # surfaced to the test below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i, c)) for i, c in enumerate(calls)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        raise errors[0]
    return results


def set_product(client, product_id: int, **fields) -> dict:
    r = client.patch(f"/admin/products/{product_id}", json=fields)
    assert r.status_code == 200, r.text
    return r.json()


def new_cart(client, items: dict[int, int]) -> str:
    r = client.post("/carts")
    assert r.status_code == 201, r.text
    cart_id = r.json()["id"]
    for product_id, quantity in items.items():
        r = client.put(f"/carts/{cart_id}/items/{product_id}", json={"quantity": quantity})
        assert r.status_code == 200, r.text
    return cart_id


def cart_total(client, cart_id: str, coupon: str | None = None) -> int:
    params = {"coupon_code": coupon} if coupon is not None else {}
    r = client.get(f"/carts/{cart_id}", params=params)
    assert r.status_code == 200, r.text
    return r.json()["total_cents"]


def stock_of(client, product_id: int) -> int:
    return next(p["stock"] for p in client.get("/products").json() if p["id"] == product_id)


def checkout(client, cart_id: str, *, key: str | None = None, coupon: str | None = None,
             expected_total: int | None = None) -> httpx.Response:
    if expected_total is None:
        expected_total = cart_total(client, cart_id, coupon)
    body = {"expected_total_cents": expected_total}
    if coupon is not None:
        body["coupon_code"] = coupon
    return client.post(f"/carts/{cart_id}/checkout", json=body,
                       headers={"Idempotency-Key": key or str(uuid.uuid4())})


def place_orders(client, count: int) -> list[dict]:
    """Place `count` successful one-unit orders of product 2."""
    orders = []
    for _ in range(count):
        r = checkout(client, new_cart(client, {2: 1}))
        assert r.status_code == 201, r.text
        orders.append(r.json())
    return orders


def earn_coupon(client) -> str:
    """Place orders up to the next milestone, generate its coupon, return the code."""
    r = client.post("/admin/coupons")
    if r.status_code == 409:
        details = r.json()["error"]["details"]
        place_orders(client, details["next_milestone"] - details["orders_placed"])
        r = client.post("/admin/coupons")
    assert r.status_code == 201, r.text
    return r.json()["code"]
