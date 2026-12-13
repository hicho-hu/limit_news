from __future__ import annotations

from contextlib import contextmanager

from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from .models import Base, NewsSource


def make_engine(database_url):
    url = make_url(database_url)
    kwargs = {"pool_pre_ping": True, "pool_recycle": 1800}
    if url.drivername.startswith("mysql"):
        kwargs["connect_args"] = {"connect_timeout": 10, "read_timeout": 30, "write_timeout": 30}
    return create_engine(url, **kwargs)


def initialize(engine, sources: list[dict]) -> None:
    if engine.dialect.name == "mysql":
        url = engine.url
        database = url.database
        if not database or not database.replace("_", "").isalnum():
            raise ValueError("数据库名只允许字母、数字和下划线")
        server = make_engine(url._replace(database=None))
        try:
            with server.begin() as conn:
                conn.exec_driver_sql(
                    f"CREATE DATABASE IF NOT EXISTS `{database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
        finally:
            server.dispose()
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory.begin() as session:
        configured = {item["key"] for item in sources}
        for row in session.scalars(select(NewsSource)):
            if row.key not in configured:
                row.enabled = False
        for item in sources:
            row = session.scalar(select(NewsSource).where(NewsSource.key == item["key"]))
            if row is None:
                row = NewsSource(key=item["key"])
                session.add(row)
            if row.feed_url and row.feed_url != item["feed_url"]:
                row.etag, row.last_modified = None, None
            for key in ["name", "feed_url", "homepage", "language", "category"]:
                setattr(row, key, item[key])
            row.enabled = item.get("enabled", True)


@contextmanager
def process_lock(data_dir):
    """跨 CLI 进程互斥；macOS/Linux 进程退出后由内核释放锁。"""
    import fcntl

    data_dir.mkdir(parents=True, exist_ok=True)
    with (data_dir / "collector.lock").open("a+") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("已有采集/翻译进程正在运行，本次跳过") from exc
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
