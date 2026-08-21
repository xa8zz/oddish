"""Modal debug capture must be safe in a long-lived, concurrent worker.

``ModalBackend.capture_diagnostics`` redirects the process-wide stdout to a
per-trial tee. Two guarantees keep the off-Modal in-process pool alive:

1. A tee whose log file has closed (its capture context ended, but a
   concurrent job's redirect exit restored ``sys.stdout`` to it) keeps
   forwarding to the primary stream instead of raising.
2. The capture is only installed inside a Modal container
   (``MODAL_IS_REMOTE=1``), where one job per process makes the global
   redirect sound.
"""

from __future__ import annotations

import contextlib
import io

import pytest
from harbor.models.environment_type import EnvironmentType

from oddish.runtime.backends.modal import _TeeTextIO
from oddish.workers.harbor.modal_debug import _capture_modal_output


def test_tee_keeps_writing_to_primary_after_secondary_closes():
    primary = io.StringIO()
    secondary = io.StringIO()
    tee = _TeeTextIO(primary, secondary)

    assert tee.write("live\n") == len("live\n")
    secondary.close()

    # Must not raise: the per-trial log is gone, the terminal is not.
    assert tee.write("\x1b[32mafter\x1b[0m\n") == len("\x1b[32mafter\x1b[0m\n")
    tee.flush()

    assert primary.getvalue() == "live\n\x1b[32mafter\x1b[0m\n"


def test_capture_is_noop_outside_modal_container(tmp_path, monkeypatch):
    monkeypatch.delenv("MODAL_IS_REMOTE", raising=False)

    ctx = _capture_modal_output(tmp_path, EnvironmentType.MODAL)

    assert isinstance(ctx, contextlib.nullcontext)
    with ctx as log_path:
        assert log_path is None
    assert not (tmp_path / "modal-output.log").exists()


def test_capture_is_noop_for_non_modal_environments(tmp_path, monkeypatch):
    monkeypatch.setenv("MODAL_IS_REMOTE", "1")

    ctx = _capture_modal_output(tmp_path, EnvironmentType.GKE)

    assert isinstance(ctx, contextlib.nullcontext)


def test_capture_installs_inside_modal_container(tmp_path, monkeypatch):
    monkeypatch.setenv("MODAL_IS_REMOTE", "1")

    with _capture_modal_output(tmp_path, EnvironmentType.MODAL) as log_path:
        assert log_path == tmp_path / "modal-output.log"
        print("captured line")

    text = (tmp_path / "modal-output.log").read_text(encoding="utf-8")
    assert "captured line" in text
