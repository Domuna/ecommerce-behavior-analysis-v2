"""Construct a lazy connection engine from validated application settings."""

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, URL

from .config import DatabaseConfig


def build_engine(config: DatabaseConfig) -> Engine:
    url = URL.create(
        "mysql+pymysql",
        username=config.user,
        password=config.password,
        host=config.host,
        port=config.port,
        database=config.schema,
        query={"charset": "utf8mb4"},
    )
    return create_engine(
        url,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={"connect_timeout": 5, "read_timeout": 30, "write_timeout": 30},
    )
