"""Standalone (off-Modal) queue worker entrypoint.

``python -m oddish.workers.queue.worker`` runs the bare core pool; the hosted
Modal worker (``worker/functions.py``) additionally performs one-time
initialisation at container start. This entrypoint does the same so a
self-hosted worker keeps hosted parity:

* ADC credentials materialised from ``GOOGLE_APPLICATION_CREDENTIALS_JSON``
  and storage paths prepared (``worker.runtime``).
* Built-in job handlers registered.
* Per-user BYOK key resolution installed (inert until a user has a key).
* GitHub hooks: QA-imported refresh and the post-SUCCESS trial notification.

    /app/.venv/bin/python -m worker_main
"""

from __future__ import annotations

import asyncio

from oddish.db.models import WorkerJobKind
from oddish.workers.analysis_trials import register_qa_imported_hook
from oddish.workers.jobs import ensure_builtin_handlers_registered
from oddish.workers.queue.worker import run_worker
from oddish.workers.queue.worker_job_single_job import PostSuccessHooks

# Importing ``worker.*`` runs ``worker/__init__`` (Logfire setup + the Modal
# function module). Off Modal that registration is inert -- no app is served
# -- and it keeps this file from re-declaring the hosted wiring.
from worker.byok_resolver import install_byok_resolver
from worker.github import notify_github_qa, notify_github_trial
from worker.runtime import configure_storage_paths

POST_SUCCESS_HOOKS: PostSuccessHooks = {
    WorkerJobKind.TRIAL: notify_github_trial,
}


def install_hosted_parity_hooks() -> None:
    """Mirror the import-time wiring of ``worker/functions.py``."""
    ensure_builtin_handlers_registered()
    install_byok_resolver()
    register_qa_imported_hook(notify_github_qa)


async def _main() -> None:
    await configure_storage_paths()
    install_hosted_parity_hooks()
    await run_worker(post_success_hooks=POST_SUCCESS_HOOKS)


def main() -> None:
    asyncio.run(_main())


if __name__ == "__main__":
    main()
