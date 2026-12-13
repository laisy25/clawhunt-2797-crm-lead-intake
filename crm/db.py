"""数据库引擎与会话。连接串只来自 ``CRM_DATABASE_URL``。"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .config import load_settings

_engines: dict[str, Engine] = {}
_sessionmakers: dict[str, sessionmaker[Session]] = {}


def get_engine(url: str | None = None) -> Engine:
    target = url or load_settings().database_url
    engine = _engines.get(target)
    if engine is None:
        engine = create_engine(
            target,
            pool_pre_ping=True,
            pool_size=5,
            max_overflow=5,
            pool_recycle=1800,
            future=True,
        )
        _engines[target] = engine
    return engine


def get_sessionmaker(url: str | None = None) -> sessionmaker[Session]:
    target = url or load_settings().database_url
    factory = _sessionmakers.get(target)
    if factory is None:
        factory = sessionmaker(
            bind=get_engine(target), expire_on_commit=False, future=True
        )
        _sessionmakers[target] = factory
    return factory


def get_db() -> Iterator[Session]:
    """FastAPI 依赖：每个请求一个 Session，结束必关闭。

    注意：写接口在 service 里显式 ``commit()``，不依赖 yield 收尾（异常路径下
    yield 之后的代码不保证执行，靠它提交会丢写）。
    """
    session = get_sessionmaker()()
    try:
        yield session
    finally:
        session.close()


def dispose_all() -> None:
    for engine in _engines.values():
        engine.dispose()
    _engines.clear()
    _sessionmakers.clear()
