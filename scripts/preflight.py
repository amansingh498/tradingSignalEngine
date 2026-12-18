"""
Production Deployment Preflight Check.
Validates settings, security guards, YAML/CSV config bundle, DB connectivity,
and optional Redis reachability before starting a production deployment.

Usage:
  python -m scripts.preflight           # Strict ENV=prod production checks
  python -m scripts.preflight --allow-dev  # Config + DB checks only (for CI/local)
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from typing import List

from intel.config_loader import IntelConfigBundle
from intel.db import IntelDatabase
from intel.pubsub import RedisEventBus
from intel.settings import get_settings

WEAK_PLACEHOLDERS = {
    "",
    "change-me",
    "change-me-in-prod",
    "change-me-before-prod",
    "replace-with-strong-random-32-char-secret",
    "secret",
    "admin",
}


async def run_preflight(allow_dev: bool = False) -> List[str]:
    errors: List[str] = []
    settings = get_settings()

    # 1. Validate YAML/CSV intel configuration bundle
    try:
        cfg = IntelConfigBundle()
        if len(cfg.companies) < 1:
            errors.append("companies.csv loaded 0 companies.")
    except Exception as exc:
        errors.append(f"IntelConfigBundle load failed: {exc}")

    # 2. Strict production checks
    if not allow_dev:
        if not settings.is_prod:
            errors.append(f"Expected ENV=prod, got ENV={settings.env!r}.")
        if settings.allow_synthetic_fallback:
            errors.append("ALLOW_SYNTHETIC_FALLBACK must be false in production.")
        key = settings.admin_api_key.strip()
        if key.lower() in WEAK_PLACEHOLDERS or len(key) < 16:
            errors.append("ADMIN_API_KEY is missing, weak, or still set to a placeholder (<16 chars).")
        if "sqlite" in settings.database_url.lower() and settings.worker_mode == "api":
            errors.append("WORKER_MODE=api with SQLite is unsafe across workers; configure PostgreSQL.")
        if any(o.strip() == "*" for o in settings.cors_origins):
            errors.append("CORS_ORIGINS cannot contain wildcard '*' in strict production mode.")

    # 3. Database ping check
    db = IntelDatabase(url=settings.database_url)
    try:
        await db.ping()
    except Exception as exc:
        errors.append(f"Database ping failed ({settings.database_url.split('@')[-1]}): {exc}")
    finally:
        await db.close()

    # 4. Redis check when REDIS_URL is configured
    bus = RedisEventBus(redis_url=settings.redis_url)
    if bus.enabled:
        try:
            ok = await bus.ping()
            if not ok:
                errors.append("Redis ping returned False.")
        except Exception as exc:
            errors.append(f"Redis ping failed: {exc}")
        finally:
            await bus.close()

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Aslan Trading Signal Engine deployment preflight check")
    parser.add_argument("--allow-dev", action="store_true", help="Skip strict ENV=prod secret/synthetic guards")
    args = parser.parse_args()

    errors = asyncio.run(run_preflight(allow_dev=args.allow_dev))
    if errors:
        print("PREFLIGHT FAILED:")
        for err in errors:
            print(f"  - {err}")
        return 1

    settings = get_settings()
    print(f"PREFLIGHT OK (env={settings.env}, worker_mode={settings.worker_mode}, redis={bool(settings.redis_url)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
