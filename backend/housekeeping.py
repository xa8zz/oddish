"""Off-Modal housekeeping loop: the scheduled sweeps Modal crons run in
``worker/functions.py`` (``reconcile_queue_state`` + ``refresh_trial_facets``),
as one long-running process for a self-hosted deployment.

Runs the same core phases against the same Postgres, defensively: a failure
in one phase is logged and swallowed so the others still run. The dashboard
precompute is intentionally omitted -- it writes to a ``modal.Dict`` and the
API already recomputes on demand when that cache is absent.

    uv run python -m housekeeping            # loop forever
    ODDISH_HOUSEKEEPING_ONCE=1 uv run python -m housekeeping   # one sweep
"""

from __future__ import annotations

import asyncio
import logging
import os
import time

from oddish.db import close_pool, get_session
from oddish.observability import configure_observability

logger = logging.getLogger("oddish.housekeeping")

RECONCILE_INTERVAL_SECONDS = float(os.environ.get("ODDISH_RECONCILE_INTERVAL_SECONDS", "300"))
FACETS_INTERVAL_SECONDS = float(os.environ.get("ODDISH_FACETS_INTERVAL_SECONDS", "900"))
RECONCILER_COMPONENT = "reconciler"


async def _phase(name: str, coro, errors: list[str]):
    """Run one sweep phase; record (never raise) its failure."""
    try:
        return await coro
    except Exception as exc:  # noqa: BLE001 - one phase must not veto the rest
        logger.exception("housekeeping phase %s failed", name)
        errors.append(f"{name}: {exc}")
        return None


async def reconcile_once() -> dict[str, object]:
    from dashboard_owner_backfill import backfill_experiment_owners
    from oddish.workers.queue.cleanup import cleanup_orphaned_queue_state
    from oddish.workers.queue.concurrency_controller import recompute_advisory_limits
    from oddish.workers.queue.runtime_status import record_queue_runtime_status
    from oddish.workers.queue.slots import cleanup_stale_queue_slots

    started = time.monotonic()
    errors: list[str] = []
    counts: dict[str, object] = {}

    stale = await _phase("stale_slots", cleanup_stale_queue_slots(), errors)
    if stale:
        counts["stale_slots_cleared"] = stale

    orphaned = await _phase("orphaned_state", cleanup_orphaned_queue_state(), errors)
    if orphaned:
        counts.update({k: v for k, v in orphaned.items() if v})

    owners = await _phase("experiment_owners", backfill_experiment_owners(), errors)
    if owners:
        counts.update({f"owners_{k}": v for k, v in owners.items() if v})

    async def _advisory():
        async with get_session() as session:
            return await recompute_advisory_limits(session)

    advisory = await _phase("advisory_limits", _advisory(), errors)
    if advisory:
        counts.update({f"advisory_{k}": v for k, v in advisory.items() if v})

    payload = {
        "ok": not errors,
        "duration_seconds": round(time.monotonic() - started, 2),
        "errors": errors,
        "counts": counts,
        "host": "housekeeping",
    }
    await _phase(
        "runtime_status",
        record_queue_runtime_status(RECONCILER_COMPONENT, payload),
        errors,
    )
    return payload


async def refresh_facets_once() -> tuple[int, int] | None:
    from oddish.core.trial_facets import rebuild_trial_facets_core

    errors: list[str] = []

    async def _rebuild():
        async with get_session() as session:
            return await rebuild_trial_facets_core(session)

    return await _phase("trial_facets", _rebuild(), errors)


async def run_forever() -> None:
    configure_observability("oddish-housekeeping")
    last_facets = 0.0
    while True:
        summary = await reconcile_once()
        logger.info("reconcile: %s", summary)
        if time.monotonic() - last_facets >= FACETS_INTERVAL_SECONDS:
            result = await refresh_facets_once()
            logger.info("trial facets: %s", result)
            last_facets = time.monotonic()
        if os.environ.get("ODDISH_HOUSEKEEPING_ONCE"):
            return
        await asyncio.sleep(RECONCILE_INTERVAL_SECONDS)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass


async def _main() -> None:
    try:
        await run_forever()
    finally:
        await close_pool()


if __name__ == "__main__":
    main()
