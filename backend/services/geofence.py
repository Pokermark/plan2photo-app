"""Phase 7: jobsite geofence math. Pure functions (no database) so they are easy to test.

Punches are NEVER blocked by the geofence - a worker with poor GPS, or picking up materials at a supply house, can
still clock in. We only record the distance + a status and let the office see it:
  inside | outside | no_geofence (job has no site coordinates) | no_gps (the punch carried no location)
"""
from __future__ import annotations

import math
from typing import Optional

EARTH_RADIUS_M = 6_371_008.8                    # IUGG mean earth radius
FEET_PER_METER = 1 / 0.3048
EARTH_RADIUS_FT = EARTH_RADIUS_M * FEET_PER_METER
FEET_PER_MILE = 5280.0
DEFAULT_RADIUS_FT = 500
MIN_RADIUS_FT, MAX_RADIUS_FT = 50, 52800        # 50 ft .. 10 miles
STATUSES = ("inside", "outside", "no_geofence", "no_gps")
MILES_FROM_FT = 2000                            # distances >= 2,000 ft are shown in miles ("0.8 mi")


def haversine_ft(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance between two lat/lng points (degrees) in feet."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi, dlmb = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * EARTH_RADIUS_FT * math.asin(min(1.0, math.sqrt(a)))


def job_radius_ft(job) -> int:
    return int(getattr(job, "geofence_radius_ft", None) or DEFAULT_RADIUS_FT)


def evaluate(job, lat: Optional[float], lng: Optional[float]) -> tuple[str, Optional[float]]:
    """(status, distance_ft) for a punch at (lat, lng) against the job's site circle."""
    if job is None or getattr(job, "site_lat", None) is None or getattr(job, "site_lng", None) is None:
        return "no_geofence", None
    if lat is None or lng is None:
        return "no_gps", None
    dist = round(haversine_ft(float(job.site_lat), float(job.site_lng), float(lat), float(lng)), 1)
    return ("inside" if dist <= job_radius_ft(job) else "outside"), dist


def format_distance(ft: float) -> str:
    """1,840 ft  /  0.8 mi"""
    if ft >= MILES_FROM_FT:
        return f"{ft / FEET_PER_MILE:.1f} mi"
    return f"{int(round(ft)):,} ft"


def label(status: Optional[str], distance_ft: Optional[float]) -> Optional[str]:
    if status == "inside":
        return "Inside geofence"
    if status == "outside":
        return "Outside geofence" + (f" \u00b7 {format_distance(distance_ft)}" if distance_ft is not None else "")
    if status == "no_gps":
        return "No GPS"
    return None
