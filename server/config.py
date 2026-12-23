import os
from functools import lru_cache

from dotenv import load_dotenv
from sqlalchemy import URL, create_engine

load_dotenv()


def required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Set {name} in the environment or .env")
    return value


@lru_cache
def database():
    url = URL.create(
        "mysql+pymysql",
        username=required("DB_USER"),
        password=os.getenv("DB_PASSWORD", ""),
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=int(os.getenv("DB_PORT", "3306")),
        database=os.getenv("DB_NAME", "sheets_sync"),
        query={"charset": "utf8mb4"},
    )
    return create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 5})
