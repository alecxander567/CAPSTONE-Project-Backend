"""Time-aware helpers for event windows (Asia/Manila).

EventDay.start_time/end_time are wall-clock times. A window whose end_time is
<= start_time crosses midnight (e.g. 22:00-02:00), so its end belongs to the
next calendar day. Attendance checks must account for that, and for a scan
just after midnight that belongs to the previous day's window.
"""

from datetime import date, datetime, timedelta
from typing import Optional

import pytz
from sqlalchemy.orm import Session

ph_tz = pytz.timezone("Asia/Manila")


def ph_now() -> datetime:
    """Current time as a timezone-aware Asia/Manila datetime."""
    return datetime.now(ph_tz)


def window_bounds(day: date, start_time, end_time) -> tuple[datetime, datetime]:
    """Absolute start/end for a day's window, rolling end to the next day."""
    start = ph_tz.localize(datetime.combine(day, start_time))
    end_day = day + timedelta(days=1) if end_time <= start_time else day
    end = ph_tz.localize(datetime.combine(end_day, end_time))
    return start, end


def window_contains(day: date, start_time, end_time, now: Optional[datetime] = None) -> bool:
    now = now or ph_now()
    start, end = window_bounds(day, start_time, end_time)
    return start <= now <= end


def event_has_open_window(event, now: Optional[datetime] = None) -> bool:
    """True if `now` falls in any of the event's day windows (overnight aware)."""
    now = now or ph_now()
    today = now.date()
    for day in (today, today - timedelta(days=1)):
        if day < event.start_date or day > event.end_date:
            continue
        window = next((d for d in event.days if d.day_date == day), None)
        if window and window_contains(day, window.start_time, window.end_time, now):
            return True
    return False


def find_ongoing_event(db: Session, now: Optional[datetime] = None):
    """Return the first event with an open window right now, or None."""
    from app.models.events import Event, EventDay

    now = now or ph_now()
    today = now.date()
    candidates = (
        db.query(Event)
        .join(EventDay, EventDay.event_id == Event.id)
        .filter(Event.start_date <= today)
        .filter(Event.end_date >= today - timedelta(days=1))
        .distinct()
        .all()
    )
    for event in candidates:
        if event_has_open_window(event, now):
            return event
    return None


# ── Timestamp storage ───────────────────────────────────────────────────────
# Store naive UTC in the database, render Asia/Manila (with offset) on output.
def utc_now_naive() -> datetime:
    return datetime.utcnow()


def to_ph_iso(dt: Optional[datetime]) -> Optional[str]:
    """Treat naive datetimes as UTC and render them in Asia/Manila."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = pytz.utc.localize(dt)
    return dt.astimezone(ph_tz).isoformat()
