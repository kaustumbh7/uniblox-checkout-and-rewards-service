import threading
from typing import Callable, TypeVar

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
