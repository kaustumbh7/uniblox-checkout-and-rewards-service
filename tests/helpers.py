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
