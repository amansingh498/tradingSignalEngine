"""
NSE Trading Session & Timezone Calendar Utilities.
All timestamps stored in UTC; displayed in IST (Asia/Kolkata).
NSE regular equity session: 09:15 - 15:30 IST (375 minutes).
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Iterable, Optional, Set
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc

SESSION_OPEN_TIME = time(9, 15)
SESSION_CLOSE_TIME = time(15, 30)
SESSION_MINUTES = 375.0


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def to_ist(dt: datetime) -> datetime:
    return ensure_utc(dt).astimezone(IST)


def format_ist(dt: datetime) -> str:
    return to_ist(dt).strftime("%Y-%m-%d %H:%M:%S IST")


class SessionCalendar:
    """Computes NSE trading days, open/close state, and fractional session durations."""

    def __init__(self, holidays: Optional[Iterable[date]] = None):
        self.holidays: Set[date] = set(holidays or [])

    def is_trading_day(self, d: date) -> bool:
        if d.weekday() >= 5:  # Saturday=5, Sunday=6
            return False
        return d not in self.holidays

    def next_trading_day(self, d: date) -> date:
        cur = d + timedelta(days=1)
        while not self.is_trading_day(cur):
            cur += timedelta(days=1)
        return cur

    def prev_trading_day(self, d: date) -> date:
        cur = d - timedelta(days=1)
        while not self.is_trading_day(cur):
            cur -= timedelta(days=1)
        return cur

    def is_market_open(self, dt: datetime) -> bool:
        ist_dt = to_ist(dt)
        if not self.is_trading_day(ist_dt.date()):
            return False
        t = ist_dt.time()
        return SESSION_OPEN_TIME <= t <= SESSION_CLOSE_TIME

    def last_session_close_utc(self, dt: datetime) -> datetime:
        ist_dt = to_ist(dt)
        d = ist_dt.date()
        if self.is_trading_day(d) and ist_dt.time() >= SESSION_CLOSE_TIME:
            close_ist = datetime.combine(d, SESSION_CLOSE_TIME, tzinfo=IST)
            return close_ist.astimezone(UTC)
        prev_d = self.prev_trading_day(d)
        close_ist = datetime.combine(prev_d, SESSION_CLOSE_TIME, tzinfo=IST)
        return close_ist.astimezone(UTC)

    def trading_minutes_between(self, start_dt: datetime, end_dt: datetime) -> float:
        """
        Counts active NSE trading minutes between start_dt and end_dt.
        Used for deterministic exponential decay in fractional trading sessions.
        """
        start_ist = to_ist(start_dt)
        end_ist = to_ist(end_dt)
        if end_ist <= start_ist:
            return 0.0

        total_minutes = 0.0
        cur_date = start_ist.date()
        end_date = end_ist.date()

        # Guard for extremely old timestamps (> 365 calendar days)
        if (end_date - cur_date).days > 365:
            return float((end_date - cur_date).days) * (5.0 / 7.0) * SESSION_MINUTES

        while cur_date <= end_date:
            if self.is_trading_day(cur_date):
                sess_open = datetime.combine(cur_date, SESSION_OPEN_TIME, tzinfo=IST)
                sess_close = datetime.combine(cur_date, SESSION_CLOSE_TIME, tzinfo=IST)
                w_start = max(start_ist, sess_open)
                w_end = min(end_ist, sess_close)
                if w_end > w_start:
                    total_minutes += (w_end - w_start).total_seconds() / 60.0
            cur_date += timedelta(days=1)

        return total_minutes

    def age_in_sessions(self, published_at: datetime, as_of: datetime) -> float:
        """
        Returns elapsed age in fractional NSE sessions (active trading minutes / 375).
        If both timestamps occur outside market hours without crossing a session
        (e.g. weekend or overnight pre-open), falls back to a tiny off-hours fraction
        bounded by wall-clock minutes / 375 * 0.1 so ordering stays strictly monotonic.
        """
        pub = ensure_utc(published_at)
        now = ensure_utc(as_of)
        if now <= pub:
            return 0.0
        active_mins = self.trading_minutes_between(pub, now)
        if active_mins > 0:
            return active_mins / SESSION_MINUTES
        # Outside market hours without crossing an open session: subtle monotonic decay
        wall_mins = (now - pub).total_seconds() / 60.0
        return min(0.25, (wall_mins / SESSION_MINUTES) * 0.1)

    def add_sessions(self, start_dt: datetime, sessions: float) -> datetime:
        """Approximate future timestamp adding N trading sessions from start_dt."""
        ist_dt = to_ist(start_dt)
        remaining_days = max(0, int(sessions))
        frac = sessions - remaining_days
        cur = ist_dt.date()
        if not self.is_trading_day(cur):
            cur = self.next_trading_day(cur)
        for _ in range(remaining_days):
            cur = self.next_trading_day(cur)
        base_dt = datetime.combine(cur, ist_dt.time(), tzinfo=IST)
        if base_dt.time() < SESSION_OPEN_TIME:
            base_dt = datetime.combine(cur, SESSION_OPEN_TIME, tzinfo=IST)
        elif base_dt.time() > SESSION_CLOSE_TIME:
            cur = self.next_trading_day(cur)
            base_dt = datetime.combine(cur, SESSION_OPEN_TIME, tzinfo=IST)
        base_dt = base_dt + timedelta(minutes=frac * SESSION_MINUTES)
        return base_dt.astimezone(UTC)

    def trading_sessions_until(self, from_dt: datetime, target_date: date) -> int:
        """Counts trading sessions from from_dt's IST date (exclusive) up to target_date (inclusive)."""
        cur = to_ist(from_dt).date()
        if target_date < cur:
            return -1
        if target_date == cur:
            return 0
        count = 0
        d = cur + timedelta(days=1)
        while d <= target_date:
            if self.is_trading_day(d):
                count += 1
            d += timedelta(days=1)
        return count
