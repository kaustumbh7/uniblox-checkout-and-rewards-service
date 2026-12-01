"""Several instances starting together each run `alembic upgrade head`."""
import os
import subprocess

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.config import settings


def test_concurrent_upgrades_of_an_empty_database_all_succeed():
    url = make_url(settings.database_url).set(database="shop_migration_race")
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    try:
        env = {**os.environ, "DATABASE_URL": url.render_as_string(hide_password=False)}
        processes = [subprocess.Popen(["alembic", "upgrade", "head"], env=env, text=True,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                     for _ in range(6)]
        outputs = [p.communicate(timeout=60)[0] for p in processes]
        assert [p.returncode for p in processes] == [0] * 6, "\n".join(outputs)

        engine = create_engine(url)
        with engine.connect() as conn:
            assert conn.scalars(text("SELECT version_num FROM alembic_version")).all() == [
                ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()]
            assert conn.scalar(text("SELECT count(*) FROM products")) == 0
        engine.dispose()
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)'))
        admin.dispose()
