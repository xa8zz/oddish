"""Modal execution backend. ``import modal`` is lazy (confined to the methods
that need it) so importing this module never pulls the SDK into a process
that lacks it."""

from __future__ import annotations

import contextlib
import logging
import os
import re
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any, TextIO, cast

from oddish.runtime.ports import Capabilities, ExecutionBackend, GpuSupport

logger = logging.getLogger(__name__)


_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")

# Process-wide reference count for ``enable_sdk_output`` (see its docstring).
_SDK_OUTPUT_LOCK = threading.Lock()
_SDK_OUTPUT_REFS = 0
_SDK_OUTPUT_EXIT: contextlib.ExitStack | None = None


class _TeeTextIO:
    """Mirror terminal output to a debug log file."""

    def __init__(self, primary, secondary) -> None:
        self._primary = primary
        self._secondary = secondary

    def write(self, data: str) -> int:
        self._primary.write(data)
        cleaned = (
            _ANSI_ESCAPE_RE.sub("", data).replace("\r\n", "\n").replace("\r", "\n")
        )
        # The secondary is a per-trial log file that closes with its capture
        # context. If this tee outlives that context (a concurrent job's
        # redirect_stdout exit can restore sys.stdout to it), terminal output
        # must still reach the primary instead of raising on a closed file.
        if cleaned and not getattr(self._secondary, "closed", False):
            self._secondary.write(cleaned)
        return len(data)

    def flush(self) -> None:
        self._primary.flush()
        if not getattr(self._secondary, "closed", False):
            self._secondary.flush()

    def isatty(self) -> bool:
        isatty = getattr(self._primary, "isatty", None)
        return bool(isatty and isatty())

    @property
    def encoding(self):
        return getattr(self._primary, "encoding", None)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._primary, name)


class ModalBackend:
    name = "modal"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            gpu=GpuSupport(
                accelerators=("H100", "H200", "A100", "L40S", "A10G", "T4"),
                max_count=8,
            ),
            private_registry_pull=True,
            network_egress="configurable",
            persistent_volumes=False,
            streaming_logs=True,
            memory_snapshot_fork=True,
            cold_start="minutes",
        )

    def harbor_env_kwargs(self, base_kwargs: dict[str, Any]) -> dict[str, Any]:
        # Harbor's default sandbox app is the anonymous "__harbor__", which
        # makes trial sandboxes unattributable in the Modal dashboard. Group
        # them under "<deployed app>-trials" instead; caller app kwargs win.
        # Exact GPU requests are a hosted invariant: H100 must not become H200
        # and ambiguous A100 must resolve to the 40GB SKU.
        app_name = f"{os.environ.get('MODAL_APP_NAME', 'oddish')}-trials"
        return {
            "app_name": app_name,
            **base_kwargs,
            "modal_exact_gpu_type": True,
        }

    async def teardown(self, external_id: str) -> bool:
        if not external_id:
            return False
        try:
            import modal

            sandbox = await modal.Sandbox.from_id.aio(external_id)
            await sandbox.terminate.aio()
        except Exception:
            logger.exception(
                "ModalBackend.teardown: failed to terminate %s", external_id
            )
            return False
        logger.info("ModalBackend.teardown: terminated %s", external_id)
        return True

    @contextlib.contextmanager
    def enable_sdk_output(self) -> Iterator[None]:
        """Stream Modal SDK output (image builds, sandbox logs) to the process
        stdout without redirecting it anywhere.

        The SDK's output manager is disabled by default, so without this a
        Modal-environment trial run from a non-Modal worker is silent. This is
        the redirect-free half of ``capture_diagnostics``, safe in a process
        that runs several jobs concurrently: ``modal.enable_output()`` swaps a
        process-global manager, so overlapping contexts are reference-counted
        here -- the first enters it, the last leaves it -- instead of each
        context installing and tearing down its own (A-enter, B-enter, A-exit
        would otherwise leave A's manager installed and go dark for B).
        """
        try:
            import modal
        except Exception as exc:
            logger.warning(
                "Modal SDK output not enabled: %s: %s", type(exc).__name__, exc
            )
            yield None
            return
        with _SDK_OUTPUT_LOCK:
            global _SDK_OUTPUT_REFS, _SDK_OUTPUT_EXIT
            if _SDK_OUTPUT_REFS == 0:
                stack = contextlib.ExitStack()
                output_manager = stack.enter_context(modal.enable_output())
                if hasattr(output_manager, "enable_image_logs"):
                    output_manager.enable_image_logs()
                if hasattr(output_manager, "set_timestamps"):
                    output_manager.set_timestamps(True)
                _SDK_OUTPUT_EXIT = stack
            _SDK_OUTPUT_REFS += 1
        try:
            yield None
        finally:
            with _SDK_OUTPUT_LOCK:
                _SDK_OUTPUT_REFS -= 1
                if _SDK_OUTPUT_REFS == 0 and _SDK_OUTPUT_EXIT is not None:
                    exit_stack, _SDK_OUTPUT_EXIT = _SDK_OUTPUT_EXIT, None
                    exit_stack.close()

    @contextlib.contextmanager
    def capture_diagnostics(self, job_dir: Path) -> Iterator[Path | None]:
        """Capture Modal SDK output into a trial-local log file."""
        log_path = job_dir / "modal-output.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)

        with contextlib.ExitStack() as stack:
            log_file = stack.enter_context(log_path.open("a", encoding="utf-8"))
            log_file.write(
                "[oddish] Capturing Modal SDK output for this trial. "
                "Image build failures will usually appear here.\n"
            )
            log_file.flush()

            stack.enter_context(
                contextlib.redirect_stdout(
                    cast(TextIO, _TeeTextIO(sys.stdout, log_file))
                )
            )
            stack.enter_context(
                contextlib.redirect_stderr(
                    cast(TextIO, _TeeTextIO(sys.stderr, log_file))
                )
            )

            try:
                import modal
            except Exception as exc:
                log_file.write(
                    f"[oddish] Failed to enable modal output capture: "
                    f"{type(exc).__name__}: {exc}\n"
                )
                log_file.flush()
                yield log_path
                return

            output_manager = stack.enter_context(modal.enable_output())
            if hasattr(output_manager, "enable_image_logs"):
                output_manager.enable_image_logs()
            if hasattr(output_manager, "set_timestamps"):
                output_manager.set_timestamps(True)

            yield log_path


_: ExecutionBackend = ModalBackend()  # structural conformance check at import
