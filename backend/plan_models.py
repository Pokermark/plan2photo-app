"""v8.40.0 Plan from photos: one row per floor plan drawn from customer photos (and an optional hand sketch).
Its own file so it doesn't collide with other work in models.py; database.py imports it before create_all(), so the
table is created on the live database (a new table - additive and safe). The uploaded photos are NOT stored - only the plan."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import utcnow


class PlanSketch(Base):
    __tablename__ = "plan_sketches"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120), default="Plan from photos")
    measurements: Mapped[str] = mapped_column(Text, default="")          # what the user typed, e.g. "living room 14x18, ceiling 9 ft"
    photo_count: Mapped[int] = mapped_column(Integer, default=0)
    has_sketch: Mapped[bool] = mapped_column(Boolean, default=False)
    plan: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)     # see services/plan_photos.py (rooms, walls, doors, windows, fixtures)
    raw_reading: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    model: Mapped[str] = mapped_column(String(60), default="")
    tokens_in: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    tokens_out: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    cost_usd: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    edits: Mapped[int] = mapped_column(Integer, default=0)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    created_by_role: Mapped[str] = mapped_column(String(20), default="")
    created_by: Mapped[str] = mapped_column(String(120), default="")
    discarded: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
