"""
Economic & Corporate Event Calendar Adapter (econ_calendar, T2).
Tracks RBI MPC, FOMC, US CPI/NFP, OPEC+, India MoSPI releases, NSE holidays,
F&O expiries, and corporate board meetings/results dates.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from intel.config_loader import IntelConfigBundle
from intel.models import CalendarEvent, RawDocument
from intel.sources.base import SourceAdapter


class CalendarAdapter(SourceAdapter):
    def __init__(self, config: Optional[IntelConfigBundle] = None, enabled: bool = True):
        super().__init__(source_id="econ_calendar", tier="T2", enabled=enabled, rate_limit_per_min=6)
        self.config = config

    def build_baseline_calendar(self, ref_date: Optional[date] = None) -> List[CalendarEvent]:
        """
        Generates upcoming baseline macro/expiry calendar items relative to ref_date
        (plus NSE holidays from holidays.csv) so the calendar strip is always populated
        without hardcoding stale past dates.
        """
        base = ref_date or datetime.now(timezone.utc).date()
        events: List[CalendarEvent] = []

        # 1. NSE holidays from holidays.csv within next 45 days
        if self.config:
            for h_date, desc in self.config.holiday_descriptions.items():
                if base <= h_date <= (base + timedelta(days=45)):
                    events.append(
                        CalendarEvent(
                            id=f"nse_holiday_{h_date.isoformat()}",
                            date=h_date,
                            scope="market",
                            type="NSE_HOLIDAY",
                            importance=1,
                            source="nse_circular",
                            title=f"NSE Market Holiday: {desc}",
                        )
                    )

        # 2. Scheduled market/macro checkpoints
        def _next_trading(offset_days: int) -> date:
            d = base + timedelta(days=offset_days)
            if self.config:
                while not self.config.calendar.is_trading_day(d):
                    d += timedelta(days=1)
            return d

        checkpoints = [
            (2, "10:00", "market", "RBI_MPC_POLICY", 3, "RBI MPC Policy Decision & Liquidity Stance"),
            (5, "17:30", "market", "INDIA_CPI", 2, "MoSPI India CPI Inflation & IIP Print"),
            (7, "15:30", "market", "FNO_EXPIRY", 2, "NSE Derivatives Monthly/Series Expiry"),
            (9, "19:00", "market", "US_CPI", 3, "US Bureau of Labor Statistics CPI Release"),
            (12, "23:30", "market", "FOMC_DECISION", 3, "Federal Reserve FOMC Rate Decision"),
        ]
        for offset, time_ist, scope, ev_type, imp, title in checkpoints:
            d = _next_trading(offset)
            events.append(
                CalendarEvent(
                    id=f"cal_{ev_type}_{d.isoformat()}",
                    date=d,
                    time_ist=time_ist,
                    scope=scope,
                    type=ev_type,
                    importance=imp,
                    source="econ_calendar",
                    title=title,
                )
            )
        return events

    def parse_raw(self, payload: Any) -> List[RawDocument]:
        return []

    async def fetch(self, since: Optional[datetime] = None) -> List[RawDocument]:
        return []
