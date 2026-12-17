"""v8.69.0 Plan2Photo "Try it free": public, no-account preview renders (APP_MODE=plan2photo only).

Kept in its own file (like photo_models.py). New tables only - additive and safe on the live database (create_all).
TryPreview.image_bytes only ever holds the WATERMARKED preview (960 px on the long side at most); the clean picture from the
render service or RunPod is watermarked in memory and never stored or sent. Rows are deleted about 24 hours after they are made.
Visitors are stored only as salted hashes (IP and device cookie), never the raw IP.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, Float, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import utcnow


class TryPreview(Base):
    __tablename__ = "p2p_try_previews"
    id: Mapped[int] = mapped_column(primary_key=True)
    token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    device_key: Mapped[str] = mapped_column(String(64), index=True)
    ip_key: Mapped[str] = mapped_column(String(64), index=True)
    kind: Mapped[str] = mapped_column(String(10), default="3d")          # "3d" (render service) or "photo" (Photo mode model)
    scene: Mapped[str] = mapped_column(String(80), default="")
    status: Mapped[str] = mapped_column(String(12), default="queued", index=True)
    service_job_id: Mapped[str] = mapped_column(String(120), default="")
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    image_bytes: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)   # watermarked JPEG only
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class TryDayStat(Base):
    """One row per day (America/Chicago): previews started, cap hits (global cap) and visitor-limit hits."""
    __tablename__ = "p2p_try_days"
    id: Mapped[int] = mapped_column(primary_key=True)
    day: Mapped[str] = mapped_column(String(10), unique=True, index=True)
    previews: Mapped[int] = mapped_column(Integer, default=0)
    finished: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    cap_hits: Mapped[int] = mapped_column(Integer, default=0)
    limit_hits: Mapped[int] = mapped_column(Integer, default=0)
    render_seconds: Mapped[float] = mapped_column(Float, default=0.0)


class TryVisitorDay(Base):
    """Previews per visitor key per day. key is 'ip:<hash>' or 'dev:<hash>'; unique visitors = distinct dev keys that day."""
    __tablename__ = "p2p_try_visitor_days"
    __table_args__ = (UniqueConstraint("day", "key", name="uq_p2p_try_visitor_day"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    day: Mapped[str] = mapped_column(String(10), index=True)
    key: Mapped[str] = mapped_column(String(80), index=True)
    count: Mapped[int] = mapped_column(Integer, default=0)
