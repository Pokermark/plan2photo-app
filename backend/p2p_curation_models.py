"""Plan2Photo(TM) favorites and named room-board collections.

One row per login. Additive table only — create_all adds it on existing SQLite and PostgreSQL
databases. Guests keep a copy in the browser; this row is the signed-in copy.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Integer
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import utcnow


class P2PCuration(Base):
    __tablename__ = "p2p_curation"

    user_id: Mapped[int] = mapped_column(ForeignKey("user_accounts.id", ondelete="CASCADE"), primary_key=True)
    company_id: Mapped[int] = mapped_column(Integer, index=True)
    favorites: Mapped[list] = mapped_column(JSON, default=list)
    collections: Mapped[list] = mapped_column(JSON, default=list)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
