from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.config import settings

engine = create_engine(settings.database_url, pool_size=20, max_overflow=20, pool_pre_ping=True)


@contextmanager
def transaction() -> Iterator[Session]:
    """One read-write transaction. Commits when the block ends, rolls back if it raises."""
    with Session(engine) as session, session.begin():
        session.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
        # A request waiting on a row lock gives up after LOCK_TIMEOUT_MS (5s by default)
        # and gets a 503, instead of holding its connection forever. SET takes no bind
        # parameters; the value is an int validated by Settings.
        session.execute(text(f"SET LOCAL lock_timeout = {settings.lock_timeout_ms}"))
        yield session


@contextmanager
def snapshot() -> Iterator[Session]:
    """A read-only transaction where every query sees the same snapshot."""
    with Session(engine) as session, session.begin():
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        yield session
