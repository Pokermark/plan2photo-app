"""Plan2Photo(TM) AI assistant usage tracking (APP_MODE=plan2photo).

Additive table only - safe on existing SQLite and PostgreSQL databases via Base.metadata.create_all().
Tracks rolling 24-hour message counts for free-try guests (per-visitor and global) and signed-in accounts.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import utcnow


class P2PAssistantUsage(Base):
    __tablename__ = "p2p_assistant_usage"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), index=True)            # "try_guest" | "account"
    actor_key: Mapped[str] = mapped_column(String(80), index=True)       # "u:<id>" or hashed device key
    ip_key: Mapped[str] = mapped_column(String(80), default="", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
