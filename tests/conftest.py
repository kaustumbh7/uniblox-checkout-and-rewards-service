import socket
import threading
import time

import httpx
import pytest
import uvicorn
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.config import settings


def create_test_database() -> None:
    url = make_url(settings.database_url)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        exists = conn.scalar(text("SELECT 1 FROM pg_database WHERE datname = :name"),
                             {"name": url.database})
        if not exists:
            conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    admin.dispose()


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="session")
def base_url():
    create_test_database()
    command.upgrade(Config("alembic.ini"), "head")

    from app.main import app

    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx.get(f"{url}/health").status_code == 200:
                break
        except httpx.TransportError:
            pass
        time.sleep(0.1)
    else:
        raise RuntimeError("test server did not start")

    yield url
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture
def reset_db(base_url):
    from app.db import transaction
    from app.seed import seed_products

    with transaction() as s:
        s.execute(text("TRUNCATE products, carts, cart_items, orders, order_items, coupons "
                       "RESTART IDENTITY CASCADE"))
        seed_products(s)


@pytest.fixture
def client(base_url, reset_db):
    with httpx.Client(base_url=base_url, timeout=30) as c:
        yield c
