"""
Environment-Driven Production Settings for Aslan Trading Signal Engine.
Reads configuration dynamically from environment variables with safe local-dev defaults
and fail-closed production guards (ENV=prod).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import List, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, Field


DEFAULT_SQLITE_PATH = Path(__file__).resolve().parent / "intel.db"


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


class AppSettings(BaseModel):
    env: str = "dev"
    allow_synthetic_fallback: bool = True
    admin_api_key: str = ""
    cors_origins: List[str] = Field(default_factory=lambda: ["*"])
    cors_origin_regex: str = ""
    crypto_exchange_id: str = "binance"
    database_url: str = ""
    redis_url: str = ""
    worker_mode: Literal["all", "api", "streamer", "scheduler"] = "all"
    log_format: str = "text"

    # X API v2 cost controls
    x_bearer_token: str = ""
    x_daily_read_cap: int = 100
    x_monthly_spend_cap_usd: float = 5.0

    # Isolated PDF limits
    pdf_max_bytes: int = 10 * 1024 * 1024
    pdf_max_pages: int = 12
    pdf_timeout_seconds: int = 15

    # Rate limits (per IP per minute)
    mutating_rate_limit_per_min: int = 60
    backtest_rate_limit_per_min: int = 15

    @property
    def is_prod(self) -> bool:
        return self.env.strip().lower() in ("prod", "production")


def normalize_database_url(raw_url: str) -> str:
    """Normalizes Postgres URLs from PaaS providers (Neon, Render, Railway) for asyncpg."""
    url = raw_url.strip()
    if not url:
        return f"sqlite+aiosqlite:///{DEFAULT_SQLITE_PATH.as_posix()}"
    if url.startswith("postgres://"):
        url = "postgresql+asyncpg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://") :]
    if url.startswith("postgresql+asyncpg://") and "?" in url:
        parts = urlsplit(url)
        raw_params = parse_qsl(parts.query, keep_blank_values=True)
        has_ssl = any(k == "ssl" for k, _ in raw_params)
        cleaned: list[tuple[str, str]] = []
        for k, v in raw_params:
            # Neon appends libpq-only parameters (channel_binding) unsupported by asyncpg.connect()
            if k == "channel_binding":
                continue
            if k == "sslmode":
                if not has_ssl:
                    cleaned.append(("ssl", v))
                    has_ssl = True
                continue
            cleaned.append((k, v))
        url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(cleaned), parts.fragment))
    return url


def get_settings() -> AppSettings:
    env = os.environ.get("ENV", "dev").strip().lower()
    is_prod = env in ("prod", "production")

    allow_synth = _parse_bool(
        os.environ.get("ALLOW_SYNTHETIC_FALLBACK"),
        default=(not is_prod),
    )

    raw_cors = os.environ.get("CORS_ORIGINS", "").strip()
    if raw_cors:
        cors_origins = [o.strip() for o in raw_cors.split(",") if o.strip()]
    else:
        cors_origins = [] if is_prod else ["*"]

    raw_db = os.environ.get("INTEL_DATABASE_URL", "").strip() or os.environ.get("DATABASE_URL", "").strip()
    db_url = normalize_database_url(raw_db)

    raw_mode = os.environ.get("WORKER_MODE", "all").strip().lower()
    worker_mode = raw_mode if raw_mode in ("all", "api", "streamer", "scheduler") else "all"

    log_fmt = os.environ.get("LOG_FORMAT", "json" if is_prod else "text").strip().lower()

    return AppSettings(
        env=env,
        allow_synthetic_fallback=allow_synth,
        admin_api_key=os.environ.get("ADMIN_API_KEY", "").strip(),
        cors_origins=cors_origins,
        cors_origin_regex=os.environ.get("CORS_ORIGIN_REGEX", "").strip(),
        crypto_exchange_id=os.environ.get("CRYPTO_EXCHANGE_ID", "binance").strip().lower() or "binance",
        database_url=db_url,
        redis_url=os.environ.get("REDIS_URL", "").strip(),
        worker_mode=worker_mode,  # type: ignore[arg-type]
        log_format=log_fmt,
        x_bearer_token=os.environ.get("X_BEARER_TOKEN", "").strip(),
        x_daily_read_cap=max(1, int(os.environ.get("X_DAILY_READ_CAP", "100"))),
        x_monthly_spend_cap_usd=max(0.0, float(os.environ.get("X_MONTHLY_SPEND_CAP_USD", "5.0"))),
        pdf_max_bytes=max(1024, int(os.environ.get("PDF_MAX_BYTES", str(10 * 1024 * 1024)))),
        pdf_max_pages=max(1, int(os.environ.get("PDF_MAX_PAGES", "12"))),
        pdf_timeout_seconds=max(2, int(os.environ.get("PDF_TIMEOUT_SECONDS", "15"))),
        mutating_rate_limit_per_min=max(1, int(os.environ.get("RATE_LIMIT_PER_MIN", "60"))),
        backtest_rate_limit_per_min=max(1, int(os.environ.get("BACKTEST_RATE_LIMIT_PER_MIN", "15"))),
    )
