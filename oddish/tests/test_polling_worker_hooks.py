"""The standalone pool must hand post-success hooks to every in-process job,
the way the Modal worker passes them to ``run_single_worker_job``."""

from __future__ import annotations

import asyncio
from functools import partial

from oddish.dispatch import cycle
from oddish.workers.queue import queue_manager
from oddish.workers.queue.worker_job_single_job import run_single_worker_job


def test_run_polling_worker_wires_post_success_hooks_into_dispatcher(monkeypatch):
    captured: dict[str, object] = {}

    async def fake_loop(dispatcher, **kwargs):
        captured["dispatcher"] = dispatcher

    monkeypatch.setattr(cycle, "run_dispatch_loop", fake_loop)

    async def hook(_trial_id: str) -> None:
        pass

    hooks = {"TRIAL": hook}
    asyncio.run(queue_manager.run_polling_worker(post_success_hooks=hooks))

    run_job = captured["dispatcher"]._run_job
    assert isinstance(run_job, partial)
    assert run_job.func is run_single_worker_job
    assert run_job.keywords == {"post_success_hooks": hooks}


def test_run_polling_worker_without_hooks_keeps_default_run_job(monkeypatch):
    captured: dict[str, object] = {}

    async def fake_loop(dispatcher, **kwargs):
        captured["dispatcher"] = dispatcher

    monkeypatch.setattr(cycle, "run_dispatch_loop", fake_loop)

    asyncio.run(queue_manager.run_polling_worker())

    assert not isinstance(captured["dispatcher"]._run_job, partial)


def test_run_assigned_queue_worker_forwards_post_success_hooks(monkeypatch):
    """The one-job-per-container path (Docker/Kubernetes dispatchers) must
    hand the hooks to drain_worker_jobs like the Modal worker does."""
    captured: dict[str, object] = {}

    async def fake_limit(_queue_key):
        return 1

    async def fake_acquire(**kwargs):
        return 0

    async def fake_release(**kwargs):
        return None

    async def fake_drain(queue_key, **kwargs):
        captured.update(kwargs)
        return 0

    monkeypatch.setattr(
        queue_manager, "load_effective_model_concurrency_limit", fake_limit
    )
    monkeypatch.setattr(queue_manager, "acquire_queue_slot", fake_acquire)
    monkeypatch.setattr(queue_manager, "release_queue_slot", fake_release)
    monkeypatch.setattr(queue_manager, "drain_worker_jobs", fake_drain)

    async def hook(_trial_id: str) -> None:
        pass

    hooks = {"TRIAL": hook}
    asyncio.run(
        queue_manager.run_assigned_queue_worker("nop_oracle", post_success_hooks=hooks)
    )

    assert captured["post_success_hooks"] is hooks
