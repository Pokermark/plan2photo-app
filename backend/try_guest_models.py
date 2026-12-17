"""v8.71.0 Plan2Photo free try with the full app: one hidden guest login per visitor device (APP_MODE=plan2photo).

New table only - additive and safe on the live database (create_all). Guests are ordinary tester-role logins whose
TesterProfile notes say "plan2photo:tryguest"; they are never shown in the staff account list and cannot sign in with a
password (random password, never stored in plain text). Their work is deleted about 24 hours after the guest was created.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import utcnow


class TryGuest(Base):
    __tablename__ = "p2p_try_guests"
    id: Mapped[int] = mapped_column(primary_key=True)
    device_key: Mapped[str] = mapped_column(String(64), index=True)
    ip_key: Mapped[str] = mapped_column(String(64), default="", index=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    job_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
