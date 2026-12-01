"""Checkouts that cannot finish: a lock wait that times out, a deadlock, and an
unexpected exception. In each case the client gets the error envelope, nothing is
written, and the same request succeeds once the cause is gone."""
import logging
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, text

from app.config import settings
from tests.helpers import checkout, new_cart, stock_of

BUSY = {"error": {"code": "LOCK_TIMEOUT",
                  "message": "The resource is busy. Nothing was changed; retry the request.",
                  "details": {}}}


@pytest.fixture
def db():
    """A connection of the test's own, outside the app's pool, used to hold row locks."""
    engine = create_engine(settings.database_url)
    with engine.connect() as conn:
        yield conn
    engine.dispose()


def busy_sqlstates(caplog) -> list[str]:
    return [r.sqlstate for r in caplog.records if hasattr(r, "sqlstate")]


def assert_nothing_written(client, cart_id: str, stock: dict[int, int]) -> None:
    assert client.get(f"/carts/{cart_id}").json()["status"] == "OPEN"
    assert {p: stock_of(client, p) for p in stock} == stock
    assert client.get("/admin/orders").json() == []


def test_checkout_waiting_on_a_locked_product_times_out(client, db, caplog):
    cart_id = new_cart(client, {1: 1})
    with db.begin():
        db.execute(text("SELECT 1 FROM products WHERE id = 1 FOR UPDATE"))
        started = time.monotonic()
        r = checkout(client, cart_id, key="k", expected_total=8999)
        waited = time.monotonic() - started
    assert r.status_code == 503 and r.json() == BUSY
    timeout = settings.lock_timeout_ms / 1000
    assert timeout <= waited < timeout + 1
    assert busy_sqlstates(caplog) == ["55P03"]                     # lock_not_available
    assert_nothing_written(client, cart_id, {1: 50})

    r = checkout(client, cart_id, key="k", expected_total=8999)   # the lock is released
    assert r.status_code == 201, r.text
    assert stock_of(client, 1) == 49


def test_checkout_chosen_as_deadlock_victim_changes_nothing(client, db, caplog):
    # The test holds product 2 while the checkout locks product 1 and waits for 2. The
    # test then asks for product 1, closing the cycle. PostgreSQL checks for a deadlock
    # after a waiter has waited deadlock_timeout (1s by default, below the app's lock
    # timeout). The test's own check is pushed out to 60s, so the checkout's check is the
    # one that finds the cycle, and the checkout is the transaction that is aborted.
    assert settings.lock_timeout_ms > 1000
    cart_id = new_cart(client, {1: 1, 2: 1})
    with db.begin(), ThreadPoolExecutor(1) as pool:
        db.execute(text("SET LOCAL deadlock_timeout = '60s'"))
        db.execute(text("SELECT 1 FROM products WHERE id = 2 FOR UPDATE"))
        pending = pool.submit(checkout, client, cart_id, key="k", expected_total=8999 + 2499)
        for _ in range(100):
            if db.scalar(text("SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted)")):
                break
            time.sleep(0.01)
        else:
            raise AssertionError("checkout never waited for product 2")
        db.execute(text("SELECT 1 FROM products WHERE id = 1 FOR UPDATE"))
        r = pending.result()
    assert r.status_code == 503 and r.json() == BUSY
    assert busy_sqlstates(caplog) == ["40P01"]                     # deadlock_detected
    assert_nothing_written(client, cart_id, {1: 50, 2: 100})

    r = checkout(client, cart_id, key="k", expected_total=8999 + 2499)
    assert r.status_code == 201, r.text
    assert (stock_of(client, 1), stock_of(client, 2)) == (49, 99)


def test_unexpected_error_mid_checkout_is_a_500_and_changes_nothing(client, monkeypatch, caplog):
    import app.checkout
    from app.db import engine

    def fail(order):
        raise RuntimeError("internal detail that must not leak")

    cart_id = new_cart(client, {1: 1})
    # order_response runs after the order, the stock decrement and the cart status
    # have been flushed, so the transaction has written rows when this raises.
    monkeypatch.setattr(app.checkout, "order_response", fail)
    r = checkout(client, cart_id, key="k", expected_total=8999)
    monkeypatch.undo()

    assert r.status_code == 500
    assert r.json() == {"error": {"code": "INTERNAL_ERROR",
                                  "message": "An unexpected error occurred.", "details": {}}}
    assert "internal detail" not in r.text
    assert_nothing_written(client, cart_id, {1: 50})
    assert engine.pool.checkedout() == 0           # the failed transaction gave its connection back

    # The same client, on the same keep-alive connection, carries on.
    for _ in range(20):
        assert client.get("/products").status_code == 200
    r = checkout(client, cart_id, key="k", expected_total=8999)
    assert r.status_code == 201, r.text

    # Logged once, by the app, with the traceback. uvicorn never saw the exception.
    [record] = [rec for rec in caplog.records if rec.levelno >= logging.ERROR]
    assert record.name == "app.errors" and "internal detail" in str(record.exc_info[1])
