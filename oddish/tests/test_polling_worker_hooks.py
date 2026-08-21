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
