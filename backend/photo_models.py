"""v8.31.0 Photo mode: one row per AI photo edit (an uploaded room / house photo staged or remodeled by an image-edit model).
Kept in its own file so it doesn't collide with other work in models.py; main.py imports it (via services/photo_mode.py) before
the database is initialised, so create_all() makes the table on the live database (a new table - additive and safe)."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, LargeBinary, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import utcnow


class PhotoEdit(Base):
    """stage: 'draft' (1280 px on the long side, the photo's own shape) or 'full' (full-resolution copy of a finished draft).
    root_id = the first edit made from the uploaded photo; parent_id = the edit this one changed (edit-by-typing) or, for a
    full-resolution copy, the draft it copies. input_bytes = the exact picture sent to the model (the upload, or the parent's
    unlabeled result). image_bytes is always UNLABELED; the 'Virtually staged' label is drawn when the picture is served."""
    __tablename__ = "photo_edits"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    root_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    parent_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    stage: Mapped[str] = mapped_column(String(10), default="draft")
    mode: Mapped[str] = mapped_column(String(12), default="stage")
    instructions: Mapped[str] = mapped_column(Text, default="")
    room: Mapped[str] = mapped_column(String(40), default="")          # living room, kitchen ... (helps the model keep the framing)
    keep: Mapped[str] = mapped_column(String(300), default="")         # things that must stay, e.g. "radiator, fireplace"
    colors: Mapped[list] = mapped_column(JSON, default=list)
    prompt: Mapped[str] = mapped_column(Text, default="")
    seed: Mapped[int] = mapped_column(Integer, default=0)
    label: Mapped[bool] = mapped_column(Boolean, default=False)
    label_text: Mapped[str] = mapped_column(String(60), default="Virtually staged")
    model: Mapped[str] = mapped_column(String(60), default="")
    service_job_id: Mapped[str] = mapped_column(String(120), default="")
    status: Mapped[str] = mapped_column(String(12), default="queued", index=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    width: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    height: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    cost_usd: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    structure_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)   # see services/photo_mode.structure_score
    attempts: Mapped[int] = mapped_column(Integer, default=1)
    checks: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)            # round 2: {"structure":..,"openings":{..},"color":[..],"issues":[..]}
    full_method: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # round 2: "upscale" (Real-ESRGAN of the approved draft)                      # 2 = retried once with a new seed
    input_bytes: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True, deferred=True)
    original_bytes: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True, deferred=True)
    image_bytes: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True, deferred=True)
    photo_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    created_by_role: Mapped[str] = mapped_column(String(20), default="")
    created_by: Mapped[str] = mapped_column(String(120), default="")
    discarded: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
