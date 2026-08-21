"""Off-Modal housekeeping loop: the scheduled sweeps Modal crons run in
``worker/functions.py`` (``reconcile_queue_state``, ``refresh_trial_facets``,
``reap_idle_gke_cluster``), as one long-running process for a self-hosted
deployment.

Parity with the Modal schedule, phase by phase:

* reconcile (every ``CLEANUP_INTERVAL``, hard ``CLEANUP_TIMEOUT``): stale
  queue slots, orphaned queue state, stale Daytona sandboxes, experiment-owner
  backfill, GitHub-id backfill, the advisory concurrency controller (only when
  ``ODDISH_DYNAMIC_MODEL_CONCURRENCY`` opts in, as on Modal), and the
  reconciler heartbeat the admin dashboard reads.
* trial facets (every ``FACETS_INTERVAL``, hard ``FACETS_TIMEOUT``).
* idle GKE cluster reaper (hourly, only when a GKE cluster is configured).

Every phase is defensive -- a failure is logged and swallowed so the others
still run -- and every sweep is wall-clock capped with ``asyncio.wait_for``
so a hung database or provider call cannot stall all future sweeps (Modal
gets the same guarantee from per-function timeouts). The dashboard precompute
is intentionally omitted: it writes to a ``modal.Dict`` and the API already
recomputes on demand when that cache is absent.

    /app/.venv/bin/python -m housekeeping            # loop forever
    ODDISH_HOUSEKEEPING_ONCE=1 ... -m housekeeping     # one sweep of each
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from oddish.config import settings
from oddish.db import close_pool, get_session
from oddish.observability import configure_observability

logger = logging.getLogger("oddish.housekeeping")


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    return float(raw) if raw else default


# Defaults mirror the Modal schedule constants in modal_app.py
# (ODDISH_MODAL_CLEANUP_*, ODDISH_MODAL_TRIAL_FACETS_REFRESH_*), read under
# their own names so a self-host can tune them without the Modal prefix.
RECONCILE_INTERVAL_SECONDS = _env_float("ODDISH_RECONCILE_INTERVAL_SECONDS", 240)
RECONCILE_TIMEOUT_SECONDS = _env_float("ODDISH_RECONCILE_TIMEOUT_SECONDS", 600)
FACETS_INTERVAL_SECONDS = _env_float("ODDISH_FACETS_INTERVAL_SECONDS", 600)
FACETS_TIMEOUT_SECONDS = _env_float("ODDISH_FACETS_TIMEOUT_SECONDS", 300)
GKE_REAPER_INTERVAL_SECONDS = _env_float("ODDISH_GKE_REAPER_INTERVAL_SECONDS", 3600)
GKE_REAPER_TIMEOUT_SECONDS = _env_float("ODDISH_GKE_REAPER_TIMEOUT_SECONDS", 600)
RECONCILER_COMPONENT = "reconciler"


def daytona_credentials_present(environ: Mapping[str, str] | None = None) -> bool:
    """Whether the Daytona SDK could authenticate (the same env the SDK reads).

    Modal always carries the key, so its reconciler runs the sandbox reaper
    unconditionally; a self-host that never provisions Daytona has nothing to
    reap, and running the phase anyway only flips the reconciler heartbeat to
    ``ok: False`` every sweep with an authentication error.
    """
    env = os.environ if environ is None else environ
    if env.get("DAYTONA_API_KEY"):
        return True
    return bool(env.get("DAYTONA_JWT_TOKEN") and env.get("DAYTONA_ORGANIZATION_ID"))


async def _phase(name: str, coro: Awaitable[Any], errors: list[str]) -> Any:
    """Run one sweep phase; record (never raise) its failure."""
    try:
        return await coro
    except Exception as exc:
        logger.exception("housekeeping phase %s failed", name)
        errors.append(f"{name}: {exc}")
        return None


async def reconcile_once() -> dict[str, object]:
    from backfill_github_id import backfill_github_id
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

    # Managed Daytona sandboxes left by terminal or stale runs; same bounded,
    # best-effort phase as the Modal reconciler (450s inside the 600s sweep).
    # Skipped when the SDK has no credentials: nothing was ever provisioned,
    # and the phase would otherwise fail every sweep (see
    # daytona_credentials_present).
    if daytona_credentials_present():

        async def _daytona() -> int:
            from oddish.runtime.backends.daytona import reap_stale_daytona_sandboxes

            return await asyncio.wait_for(reap_stale_daytona_sandboxes(), 450)

        deleted = await _phase("daytona_terminal_cleanup", _daytona(), errors)
        if deleted:
            counts["daytona_terminal_deleted"] = deleted
    else:
        logger.debug("daytona_terminal_cleanup skipped: no Daytona credentials")

    owners = await _phase("experiment_owners", backfill_experiment_owners(), errors)
    if owners:
        counts.update({f"owners_{k}": v for k, v in owners.items() if v})

    # Bounded and wall-clock capped like the Modal phase, so a slow Clerk
    # cannot push this best-effort backfill toward the sweep's hard ceiling.
    gid = await _phase(
        "github_id_backfill",
        backfill_github_id(max_users=200, time_budget_seconds=60.0),
        errors,
    )
    if gid is not None:
        counts.update({f"github_id_{k}": int(v) for k, v in gid.as_dict().items() if v})

    # DEPRECATED advisory controller: Modal runs it only for deployments that
    # opt in via ODDISH_DYNAMIC_MODEL_CONCURRENCY; same gate here.
    if settings.dynamic_model_concurrency:

        async def _advisory() -> dict[str, int]:
            async with get_session() as session:
                return await recompute_advisory_limits(session)

        advisory = await _phase("advisory_limits", _advisory(), errors)
        if advisory:
            counts["advisory_limits_updated"] = len(advisory)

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

    async def _rebuild() -> tuple[int, int]:
        async with get_session() as session:
            return await rebuild_trial_facets_core(session)

    return await _phase("trial_facets", _rebuild(), [])


async def reap_gke_cluster_once() -> str | None:
    """The hourly idle-cluster reaper (the delete half of zero-touch GKE)."""
    from worker.gke_cluster_reaper import reap_idle_cluster

    return await _phase("gke_cluster_reaper", reap_idle_cluster(), [])


async def _timed(name: str, fn: Callable[[], Awaitable[Any]], timeout: float) -> Any:
    """Hard wall-clock cap per sweep, mirroring Modal's per-function timeout."""
    try:
        return await asyncio.wait_for(fn(), timeout=timeout)
    except asyncio.TimeoutError:
        logger.error(
            "housekeeping sweep %s exceeded %.0fs and was cancelled", name, timeout
        )
        return None


async def run_forever() -> None:
    configure_observability("oddish-housekeeping")
    # The GKE reaper authenticates via ADC; materialise the service-account
    # JSON exactly like the worker does (GOOGLE_APPLICATION_CREDENTIALS_JSON
    # -> file + GOOGLE_APPLICATION_CREDENTIALS). A no-op without the secret.
    from worker.runtime import materialize_gcp_adc_credentials

    materialize_gcp_adc_credentials()
    gke_enabled = bool(settings.gke_cluster_name)
    last_facets = float("-inf")
    last_reap = float("-inf")
    while True:
        summary = await _timed("reconcile", reconcile_once, RECONCILE_TIMEOUT_SECONDS)
        logger.info("reconcile: %s", summary)
        now = time.monotonic()
        if now - last_facets >= FACETS_INTERVAL_SECONDS:
            result = await _timed(
                "trial_facets", refresh_facets_once, FACETS_TIMEOUT_SECONDS
            )
            logger.info("trial facets: %s", result)
            last_facets = now
        if gke_enabled and now - last_reap >= GKE_REAPER_INTERVAL_SECONDS:
            outcome = await _timed(
                "gke_cluster_reaper", reap_gke_cluster_once, GKE_REAPER_TIMEOUT_SECONDS
            )
            logger.info("gke cluster reaper: %s", outcome)
            last_reap = now
        if os.environ.get("ODDISH_HOUSEKEEPING_ONCE"):
            return
        await asyncio.sleep(RECONCILE_INTERVAL_SECONDS)


async def _main() -> None:
    try:
        await run_forever()
    finally:
        await close_pool()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
