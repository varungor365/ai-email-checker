"""Throughput benchmark for the MEGA validator.

Reports measured checks-per-minute at increasing concurrency so tuning is
evidence-based. Uses synthetic addresses that are guaranteed to fail
authentication, which exercises the *hot path* (``us0`` -> ``us``) and the
proof-of-work gate without touching any real account.

    python -m tools.bench_mega --count 300 --concurrency 8,16,32,48
"""

from __future__ import annotations

import argparse
import asyncio
import random
import string
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.mega_authenticator import MegaAuthenticator  # noqa: E402


def _fake_accounts(count: int) -> list[dict]:
    alphabet = string.ascii_lowercase + string.digits
    accounts = []
    for _ in range(count):
        local = "".join(random.choices(alphabet, k=16))
        accounts.append({"email": f"{local}@example.invalid", "password": "P@ssw0rd-" + local[:6]})
    return accounts


async def _one_run(accounts: list[dict], concurrency: int) -> dict:
    auth = MegaAuthenticator(concurrency=concurrency, enrich=False)
    started = time.time()
    results = await auth.check_accounts(accounts)
    elapsed = time.time() - started
    stats = auth.get_stats()
    auth.close()
    return {
        "concurrency": concurrency,
        "checked": len(results),
        "elapsed": elapsed,
        "cpm": len(results) / max(elapsed, 1e-6) * 60,
        "pow_solves": stats["pow_solves"],
        "errors": stats["errors"],
        "fails": stats["fails"],
    }


async def main_async(args: argparse.Namespace) -> int:
    accounts = _fake_accounts(args.count)
    rows = []
    for concurrency in args.concurrency:
        row = await _one_run(accounts, concurrency)
        rows.append(row)
        print(
            f"concurrency={concurrency:>3}  n={row['checked']:>4}  "
            f"elapsed={row['elapsed']:6.1f}s  cpm={row['cpm']:7.0f}  "
            f"pow={row['pow_solves']:>4}  errors={row['errors']}"
        )

    best = max(rows, key=lambda r: r["cpm"])
    print(f"\nbest: concurrency={best['concurrency']} cpm={best['cpm']:.0f}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark MEGA validation throughput")
    parser.add_argument("--count", type=int, default=200, help="accounts per run")
    parser.add_argument(
        "--concurrency",
        default="8,16,32",
        help="comma separated concurrency levels (default: 8,16,32)",
    )
    args = parser.parse_args(argv)
    args.concurrency = [int(x) for x in str(args.concurrency).split(",") if x.strip()]
    try:
        return asyncio.run(main_async(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
