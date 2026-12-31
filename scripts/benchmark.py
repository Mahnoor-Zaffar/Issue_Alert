"""Benchmark the claimability engine and feed queries offline.

Uses a temporary SQLite database and a fake GitHub client, so it needs no
token, makes no network calls and never touches ./data. Results exclude GitHub
and LLM latency by design.

Usage:

    python -m scripts.benchmark
"""

import argparse
import asyncio
import json
import logging
import os
import platform
import statistics
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("GITHUB_TOKEN", "benchmark")
os.environ.setdefault("LLM_API_KEY", "benchmark")

from claimability import policy
from claimability import service as service_module
from claimability.service import ClaimabilityService
from config.settings import settings
from db.store import get_connection, init_db, insert_issue, list_issues
from tests.claimability_helpers import make_issue, make_snapshot

QUOTA = {"pools": {"core": {"limit": 5000, "remaining": 4000, "reset_epoch": None}}}


class OfflineGitHub:
    """Returns a complete snapshot immediately."""

    async def fetch(self, issue, *, previous_evidence=None):
        return make_snapshot(), QUOTA

    async def close(self):
        return None


def summarize(samples_ms: list[float]) -> dict:
    cuts = statistics.quantiles(samples_ms, n=100, method="inclusive")
    return {
        "samples": len(samples_ms),
        "p50_ms": round(cuts[49], 3),
        "p95_ms": round(cuts[94], 3),
        "p99_ms": round(cuts[98], 3),
    }


def timed(function, repeat: int) -> list[float]:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter() - started) * 1000)
    return samples


def seed_issues(count: int) -> None:
    created = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for github_id in range(1, count + 1):
        insert_issue({**make_issue(github_id), "created_at": created})


async def verify_all(engine: ClaimabilityService, count: int, *, force: bool) -> list[float]:
    samples = []
    for github_id in range(1, count + 1):
        started = time.perf_counter()
        result = await engine.verify(github_id, force=force, source="benchmark")
        samples.append((time.perf_counter() - started) * 1000)
        if result["status"] != "eligible":
            raise RuntimeError(f"Unexpected decision: {result['status']} {result['reason_codes']}")
    return samples


async def run(args: argparse.Namespace) -> dict:
    snapshot = make_snapshot()
    results = {
        "Policy decision": summarize(
            timed(lambda: policy.evaluate_snapshot(snapshot, github_id=1), args.decisions),
        )
    }
    # Budget and log files belong to the real daemon; keep the benchmark off them.
    service_module.read_rate_limit = lambda: QUOTA
    engine = ClaimabilityService(client=OfflineGitHub())
    engine._log = logging.getLogger("benchmark.decisions")
    engine._log.propagate = False
    engine.budget.refresh()

    seed_issues(args.issues)
    results["Verify, new decision stored"] = summarize(await verify_all(engine, args.verifications, force=True))
    results["Verify, fresh result reused"] = summarize(await verify_all(engine, args.verifications, force=False))
    results[f"Feed page of 50 from {args.issues:,} issues"] = summarize(timed(lambda: list_issues(limit=50), 200))
    with get_connection() as conn:
        stored = conn.execute("SELECT COUNT(*) FROM issue_eligibility").fetchone()[0]
    if stored != args.verifications:
        raise RuntimeError(f"Expected {args.verifications} stored decisions, found {stored}")
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--decisions", type=int, default=5000)
    parser.add_argument("--issues", type=int, default=5000)
    parser.add_argument("--verifications", type=int, default=500)
    args = parser.parse_args()
    if args.verifications > args.issues:
        parser.error("--verifications cannot exceed --issues")

    logging.disable(logging.INFO)
    with tempfile.TemporaryDirectory(prefix="issue-alert-bench-") as directory:
        settings.database_path = Path(directory) / "bench.db"
        init_db()
        results = asyncio.run(run(args))
    print(
        json.dumps(
            {
                "environment": {
                    "python": platform.python_version(),
                    "platform": platform.platform(),
                    "cpus": os.cpu_count(),
                },
                "parameters": vars(args),
                "results": results,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
