import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url


@pytest.fixture(scope="session")
def mysql():
    url = os.getenv("TEST_MYSQL_URL")
    if not url:
        pytest.skip("Set TEST_MYSQL_URL for MySQL integration tests")
    # Use a new database every run. Never initialize or truncate the supplied one.
    name = "sync_test_" + uuid4().hex
    admin = create_engine(url)
    engine = create_engine(make_url(url).set(database=name))
    with admin.begin() as conn:
        conn.exec_driver_sql(f"CREATE DATABASE {name}")
    try:
        sql = (Path(__file__).parents[1] / "create_tables.sql").read_text(
            encoding="utf8"
        )
        delimiter, statement = ";", ""
        with engine.begin() as conn:
            for line in sql.splitlines():
                if line.startswith("DELIMITER "):
                    delimiter = line.split()[1]
                    continue
                statement += line + "\n"
                if line.endswith(delimiter):
                    conn.exec_driver_sql(statement.strip()[: -len(delimiter)])
                    statement = ""
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.exec_driver_sql(f"DROP DATABASE {name}")
        admin.dispose()


@pytest.fixture
def db(mysql):
    with mysql.begin() as conn:
        for table in ("users", "change_log", "sheet_receipts"):
            conn.exec_driver_sql(f"DELETE FROM {table}")
    return mysql
