import logging
import sys
import time
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Float, Integer, MetaData, String, Table, create_engine, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.pool import StaticPool

from . import observability as obs
from .settings import Settings

# Connection-level failures only (not IntegrityError/DataError). PoolTimeoutError = pool exhausted.
CONNECTION_ERRORS = (OperationalError, InterfaceError, PoolTimeoutError)

metadata = MetaData()
orders_table = Table(
    "orders", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("item", String, nullable=False),
    Column("amount", Float, nullable=False),
    Column("payment_status", String, nullable=False),
    Column("request_id", String),
    Column("created_at", DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)),
)


def build_engine(s: Settings) -> Engine:
    if s.database_url:
        kw = {}
        if ":memory:" in s.database_url:
            kw = {"poolclass": StaticPool, "connect_args": {"check_same_thread": False}}
        return create_engine(s.database_url, **kw)
    url = URL.create("postgresql+psycopg", username=s.db_user, password=s.db_password,
                     host=s.db_host, port=s.db_port, database=s.db_name)
    return create_engine(url, pool_size=s.db_pool_size, max_overflow=0, pool_pre_ping=True, pool_timeout=3,
                         connect_args={"connect_timeout": 3})


def init_db(engine: Engine, timeout_s: float, sleep=time.sleep) -> None:
    """Create tables, retrying every second; exit(1) when the timeout is exceeded."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            metadata.create_all(engine)
            return
        except CONNECTION_ERRORS as exc:
            if time.monotonic() >= deadline:
                obs.log.error("database connection failed", extra={"error": obs.fmt_exc(getattr(exc, "orig", None) or exc)})
                logging.shutdown()
                sys.exit(1)
            sleep(1)


def record_db_error(exc: BaseException) -> None:
    obs.DB_ERRORS.labels(obs.SERVICE).inc()
    obs.log.error("database connection failed", extra={"error": obs.fmt_exc(getattr(exc, "orig", None) or exc)})


def ping(engine: Engine) -> None:
    with engine.connect() as c:
        c.execute(text("SELECT 1"))
