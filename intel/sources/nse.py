"""
NSE Corporate Announcements & Market/Surveillance Data Adapters (T1).
Handles NSE browser-cookie session + graceful degradation when blocked,
plus offline parse_raw() for recorded JSON/CSV fixtures.
"""
from __future__ import annotations

import csv
import io
import time
from datetime import datetime, date, timezone
from typing import Any, Dict, List, Optional

import httpx

from intel.models import CalendarEvent, FlowSnapshot, RawDocument
from intel.sessions import IST, ensure_utc
from intel.sources.base import SourceAdapter


def _parse_nse_dt(dt_str: str) -> datetime:
    if not dt_str:
        return datetime.now(timezone.utc)
    s = dt_str.strip()
    for fmt in (
        "%d-%b-%Y %H:%M:%S",
        "%d-%b-%Y %H:%M",
        "%d-%m-%Y %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
        "%d-%b-%Y",
    ):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.replace(tzinfo=IST).astimezone(timezone.utc)
        except ValueError:
            continue
    try:
        return ensure_utc(datetime.fromisoformat(s))
    except Exception:
        return datetime.now(timezone.utc)


class NseCorpAnnouncementsAdapter(SourceAdapter):
    """Fetches NSE equity corporate announcements."""

    BASE_URL = "https://www.nseindia.in"
    FALLBACK_BASE_URL = "https://www.nseindia.com"
    ANN_URL = "https://www.nseindia.in/api/corporate-announcements?index=equities"
    FALLBACK_ANN_URL = "https://www.nseindia.com/api/corporate-announcements?index=equities"

    def __init__(self, enabled: bool = True, rate_limit_per_min: int = 20):
        super().__init__(
            source_id="nse_corp_ann",
            tier="T1",
            enabled=enabled,
            rate_limit_per_min=rate_limit_per_min,
        )

    def parse_raw(self, payload: Any) -> List[RawDocument]:
        items = payload if isinstance(payload, list) else payload.get("data", []) if isinstance(payload, dict) else []
        docs: List[RawDocument] = []
        now = datetime.now(timezone.utc)

        for item in items:
            if not isinstance(item, dict):
                continue
            symbol = str(item.get("symbol") or "").strip().upper() or None
            subject = str(item.get("desc") or item.get("subject") or "").strip()
            body = str(item.get("attchmntText") or item.get("sm_name") or subject).strip()
            if not subject and not body:
                continue
            att_url = str(item.get("attchmntFile") or "").strip()
            if att_url and att_url.startswith("/"):
                att_url = f"{self.BASE_URL}{att_url}"
            ext_id = str(
                item.get("seq_id")
                or item.get("an_dt", "") + "_" + (symbol or "") + "_" + subject[:40]
            ).strip()
            pub_dt = _parse_nse_dt(str(item.get("an_dt") or item.get("sort_date") or ""))
            title = f"{symbol}: {subject}" if symbol else subject
            raw_hash = self.compute_hash(f"{symbol}|{title}|{body}")
            docs.append(
                RawDocument(
                    source_id=self.source_id,
                    external_id=ext_id,
                    url=att_url,
                    title=title,
                    body=body,
                    published_at_utc=pub_dt,
                    fetched_at=now,
                    lang="en",
                    raw_hash=raw_hash,
                    symbol_hint=symbol,
                    metadata={
                        "isin": item.get("sm_isin", ""),
                        "company": item.get("sm_name", ""),
                        "attachment": att_url,
                    },
                )
            )
        return docs

    async def fetch(self, since: Optional[datetime] = None) -> List[RawDocument]:
        if not self.enabled or self.is_circuit_open():
            return []
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": f"{self.BASE_URL}/companies-listing/corporate-filings-announcements",
        }
        await self._respect_rate_limit()
        t0 = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds, follow_redirects=True) as client:
                resp = await client.get(self.ANN_URL, headers=headers)
                if resp.status_code in (401, 403):
                    home_resp = await client.get(self.FALLBACK_BASE_URL, headers=headers)
                    cookies = dict(home_resp.cookies)
                    resp = await client.get(self.FALLBACK_ANN_URL, headers=headers, cookies=cookies)
                resp.raise_for_status()
                data = resp.json()
            docs = self.parse_raw(data)
            if since:
                since_utc = ensure_utc(since)
                docs = [d for d in docs if d.published_at_utc >= since_utc]
            self.record_success(lag_seconds=time.monotonic() - t0)
            return docs
        except Exception as exc:
            self.record_failure(str(exc))
            return []


class NseMarketDataAdapter(SourceAdapter):
    """
    Parses NSE bhavcopy (delivery %), option chain (OI/PCR), FII/DII provisional flows,
    board meetings (calendar), and F&O ban / surveillance lists.
    """

    BASE_URL = "https://www.nseindia.in"
    BOARD_MEETINGS_URL = "https://www.nseindia.in/api/corporate-board-meetings?index=equities"
    FII_DII_URL = "https://www.nseindia.in/api/fiidiiTradeReact"
    FNO_BAN_URL = "https://nsearchives.nseindia.com/content/fo/fo_secban.csv"

    def __init__(self, enabled: bool = True, rate_limit_per_min: int = 15):
        super().__init__(
            source_id="nse_data",
            tier="T1",
            enabled=enabled,
            rate_limit_per_min=rate_limit_per_min,
        )
        self.latest_board_meetings: List[CalendarEvent] = []
        self.latest_fii_dii: Optional[Dict[str, float]] = None

    def parse_bhavcopy_csv(self, csv_text: str, trade_date: Optional[date] = None) -> List[FlowSnapshot]:
        snapshots: List[FlowSnapshot] = []
        reader = csv.DictReader(io.StringIO(csv_text.strip()))
        for row in reader:
            cleaned = {k.strip(): (v.strip() if v else "") for k, v in row.items() if k}
            series = cleaned.get("SERIES", "EQ")
            if series not in ("EQ", "BE", ""):
                continue
            sym = cleaned.get("SYMBOL", "").upper()
            if not sym:
                continue
            try:
                close_p = float(cleaned.get("CLOSE_PRICE") or cleaned.get("CLOSE") or 0.0)
                prev_p = float(cleaned.get("PREV_CLOSE") or cleaned.get("PREVCLOSE") or close_p)
                deliv_pct = float(cleaned.get("DELIV_PER") or cleaned.get("DELIVERY_PCT") or 0.0)
                dt_str = cleaned.get("DATE1") or cleaned.get("TIMESTAMP") or ""
                snap_date = trade_date or _parse_nse_dt(dt_str).date()
                pct_chg = ((close_p - prev_p) / prev_p * 100.0) if prev_p > 0 else 0.0
                snapshots.append(
                    FlowSnapshot(
                        symbol=sym,
                        date=snap_date,
                        delivery_pct=deliv_pct,
                        price_change_pct=round(pct_chg, 2),
                    )
                )
            except (ValueError, TypeError):
                continue
        return snapshots

    def parse_option_chain_json(self, symbol: str, payload: Dict[str, Any]) -> Dict[str, float]:
        records = payload.get("records", {}) if isinstance(payload, dict) else {}
        data_rows = records.get("data", [])
        total_ce_oi = 0.0
        total_pe_oi = 0.0
        total_ce_chg = 0.0
        total_pe_chg = 0.0
        for row in data_rows:
            ce = row.get("CE") or {}
            pe = row.get("PE") or {}
            total_ce_oi += float(ce.get("openInterest") or 0.0)
            total_pe_oi += float(pe.get("openInterest") or 0.0)
            total_ce_chg += float(ce.get("changeinOpenInterest") or 0.0)
            total_pe_chg += float(pe.get("changeinOpenInterest") or 0.0)
        total_oi = total_ce_oi + total_pe_oi
        pcr = (total_pe_oi / total_ce_oi) if total_ce_oi > 0 else 1.0
        prev_oi = total_oi - (total_ce_chg + total_pe_chg)
        oi_chg_pct = ((total_ce_chg + total_pe_chg) / prev_oi * 100.0) if prev_oi > 0 else 0.0
        return {
            "symbol": symbol.upper(),
            "oi": round(total_oi, 2),
            "oi_change_pct": round(oi_chg_pct, 2),
            "pcr": round(pcr, 3),
        }

    def parse_fii_dii_json(self, payload: Any) -> Dict[str, float]:
        rows = payload if isinstance(payload, list) else []
        fii_net = 0.0
        dii_net = 0.0
        for row in rows:
            cat = str(row.get("category") or "").upper()
            net = float(str(row.get("netValue") or "0").replace(",", ""))
            if "FII" in cat or "FPI" in cat:
                fii_net = net
            elif "DII" in cat:
                dii_net = net
        return {"fii_net_cr": fii_net, "dii_net_cr": dii_net}

    def parse_board_meetings(self, payload: Any) -> List[CalendarEvent]:
        rows = payload if isinstance(payload, list) else []
        events: List[CalendarEvent] = []
        for row in rows:
            sym = str(row.get("bm_symbol") or row.get("symbol") or "").strip().upper()
            purpose = str(row.get("bm_purpose") or row.get("purpose") or "").strip()
            dt_str = str(row.get("bm_date") or row.get("meetingDate") or "").strip()
            if not sym or not dt_str:
                continue
            dt = _parse_nse_dt(dt_str).date()
            is_results = any(k in purpose.lower() for k in ("financial result", "quarterly result", "audited", "unaudited"))
            ev_type = "RESULTS" if is_results else "BOARD_MEETING"
            importance = 3 if is_results else 2
            events.append(
                CalendarEvent(
                    id=f"nse_bm_{sym}_{dt.isoformat()}_{ev_type}",
                    date=dt,
                    scope="symbol",
                    symbol=sym,
                    type=ev_type,
                    importance=importance,
                    source="nse_data",
                    title=f"{sym}: {purpose}",
                )
            )
        return events

    def parse_fno_ban_csv(self, csv_text: str) -> List[str]:
        banned: List[str] = []
        for line in csv_text.splitlines():
            parts = [p.strip().upper() for p in line.split(",") if p.strip()]
            if len(parts) >= 2 and parts[0].isdigit():
                banned.append(parts[1])
        return banned

    async def fetch(self, since: Optional[datetime] = None) -> List[RawDocument]:
        if not self.enabled or self.is_circuit_open():
            return []
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
            "Referer": self.BASE_URL,
        }
        docs: List[RawDocument] = []
        now = datetime.now(timezone.utc)
        await self._respect_rate_limit()
        t0 = time.monotonic()
        any_ok = False
        last_err: Optional[str] = None
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds, follow_redirects=True) as client:
                try:
                    fii_resp = await client.get(self.FII_DII_URL, headers=headers)
                    if fii_resp.status_code == 200:
                        any_ok = True
                        fii_data = self.parse_fii_dii_json(fii_resp.json())
                        self.latest_fii_dii = fii_data
                        docs.append(
                            RawDocument(
                                source_id=self.source_id,
                                external_id=f"fii_dii_{now.date().isoformat()}",
                                url=self.FII_DII_URL,
                                title=f"NSE FII/DII Provisional Flows ({now.date().isoformat()})",
                                body=f"FII Net: {fii_data['fii_net_cr']} Cr, DII Net: {fii_data['dii_net_cr']} Cr",
                                published_at_utc=now,
                                fetched_at=now,
                                raw_hash=self.compute_hash(f"fii_dii_{now.date().isoformat()}_{fii_data}"),
                                metadata={"kind": "fii_dii", **fii_data},
                            )
                        )
                except Exception as exc:
                    last_err = str(exc)
                try:
                    bm_resp = await client.get(self.BOARD_MEETINGS_URL, headers=headers)
                    if bm_resp.status_code == 200:
                        any_ok = True
                        self.latest_board_meetings = self.parse_board_meetings(bm_resp.json())
                except Exception as exc:
                    last_err = str(exc)
                try:
                    ban_resp = await client.get(self.FNO_BAN_URL, headers=headers)
                    if ban_resp.status_code == 200:
                        any_ok = True
                        banned = self.parse_fno_ban_csv(ban_resp.text)
                        for sym in banned:
                            docs.append(
                                RawDocument(
                                    source_id=self.source_id,
                                    external_id=f"fno_ban_{sym}_{now.date().isoformat()}",
                                    url=self.FNO_BAN_URL,
                                    title=f"{sym}: Included in NSE F&O Ban List",
                                    body=f"NSE F&O Ban List active for {sym}",
                                    published_at_utc=now,
                                    fetched_at=now,
                                    raw_hash=self.compute_hash(f"fno_ban_{sym}_{now.date().isoformat()}"),
                                    symbol_hint=sym,
                                    metadata={"kind": "fno_ban", "symbol": sym},
                                )
                            )
                except Exception as exc:
                    last_err = str(exc)
            if any_ok:
                self.record_success(lag_seconds=time.monotonic() - t0)
            else:
                self.record_failure(last_err or "All NSE market data sub-requests failed")
            return docs
        except Exception as exc:
            self.record_failure(str(exc))
            return []
