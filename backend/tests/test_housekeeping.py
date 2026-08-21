"""The off-Modal housekeeping loop must keep Modal-cron parity and never hang."""

from __future__ import annotations

import asyncio

import housekeeping
import pytest


@pytest.mark.asyncio
async def test_timed_sweep_is_cancelled_at_its_hard_ceiling():
    async def hangs():
        await asyncio.sleep(60)

    result = await housekeeping._timed("hang", hangs, timeout=0.05)

    assert result is None


@pytest.mark.asyncio
async def test_phase_failure_is_recorded_not_raised():
    errors: list[str] = []

    async def boom():
        raise RuntimeError("db down")

    result = await housekeeping._phase("boom", boom(), errors)

    assert result is None
    assert errors == ["boom: db down"]


@pytest.mark.asyncio
async def test_reconcile_gates_advisory_controller_like_modal(monkeypatch):
    """The deprecated advisory controller runs only when
    ODDISH_DYNAMIC_MODEL_CONCURRENCY opts in, as in worker/functions.py."""
    ran: list[str] = []

    async def stale():
        ran.append("stale")
        return 0

    async def orphaned():
        ran.append("orphaned")
        return {}

    async def owners(**_):
        ran.append("owners")
        return {}

    class _Gid:
        def as_dict(self):
            return {}

    async def gid(**_):
        ran.append("github_id")
        return _Gid()

    async def advisory(session):
        ran.append("advisory")
        return {}

    async def status(component, payload):
        ran.append(f"status:{component}:{payload['ok']}")

    async def daytona(**_):
        ran.append("daytona")
        return 0

    import backfill_github_id as gid_mod
    import dashboard_owner_backfill as owners_mod
    from oddish.workers.queue import (
        cleanup,
        concurrency_controller,
        runtime_status,
        slots,
    )

    monkeypatch.setattr(slots, "cleanup_stale_queue_slots", stale)
    monkeypatch.setattr(cleanup, "cleanup_orphaned_queue_state", orphaned)
    monkeypatch.setattr(owners_mod, "backfill_experiment_owners", owners)
    monkeypatch.setattr(gid_mod, "backfill_github_id", gid)
    monkeypatch.setattr(concurrency_controller, "recompute_advisory_limits", advisory)
    monkeypatch.setattr(runtime_status, "record_queue_runtime_status", status)
    from oddish.runtime.backends import daytona as daytona_mod

    monkeypatch.setattr(daytona_mod, "reap_stale_daytona_sandboxes", daytona)

    monkeypatch.setattr(housekeeping.settings, "dynamic_model_concurrency", False)
    monkeypatch.setenv("DAYTONA_API_KEY", "test-key")
    payload = await housekeeping.reconcile_once()
    assert payload["ok"] is True
    assert "daytona" in ran
    assert "advisory" not in ran
    assert ran[-1] == "status:reconciler:True"

    # Without Daytona credentials the reaper is skipped, not failed: the
    # heartbeat must stay ok for a self-host that never provisions Daytona.
    ran.clear()
    monkeypatch.delenv("DAYTONA_API_KEY")
    monkeypatch.delenv("DAYTONA_JWT_TOKEN", raising=False)
    monkeypatch.delenv("DAYTONA_ORGANIZATION_ID", raising=False)
    payload = await housekeeping.reconcile_once()
    assert payload["ok"] is True
    assert "daytona" not in ran

    ran.clear()
    monkeypatch.setattr(housekeeping.settings, "dynamic_model_concurrency", True)
    await housekeeping.reconcile_once()
    assert "advisory" in ran


def test_daytona_credentials_present_matches_the_sdk_env_contract():
    assert housekeeping.daytona_credentials_present({}) is False
    assert housekeeping.daytona_credentials_present({"DAYTONA_API_KEY": "k"}) is True
    assert housekeeping.daytona_credentials_present({"DAYTONA_JWT_TOKEN": "j"}) is False
    assert (
        housekeeping.daytona_credentials_present(
            {"DAYTONA_JWT_TOKEN": "j", "DAYTONA_ORGANIZATION_ID": "o"}
        )
        is True
    )
