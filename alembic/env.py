from alembic import context
from sqlalchemy import create_engine, func, select

from app.config import settings

# Key for the advisory lock that serialises migration runs. Any fixed number works, as
# long as nothing else in the database uses the same one (coupon generation uses 4242).
MIGRATION_LOCK_KEY = 4243

# Migrations are hand-written, so no target metadata is needed for autogenerate.
engine = create_engine(settings.database_url)

with engine.connect() as connection:
    context.configure(connection=connection)
    with context.begin_transaction():
        # Every instance runs this at start-up. The lock makes concurrent runs queue: the
        # first migrates, the rest then read the version it committed and do nothing.
        # It is a transaction lock taken inside Alembic's transaction, so it is held until
        # that transaction commits. Taking it before context.configure() would start a
        # transaction Alembic treats as the caller's, which it then never commits.
        connection.execute(select(func.pg_advisory_xact_lock(MIGRATION_LOCK_KEY)))
        context.run_migrations()

engine.dispose()
