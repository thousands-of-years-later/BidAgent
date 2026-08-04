from __future__ import annotations

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """共享的 SQLAlchemy 声明式基类。"""
