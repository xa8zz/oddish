"""Modal debug capture must be safe in a long-lived, concurrent worker.

``ModalBackend.capture_diagnostics`` redirects the process-wide stdout to a
per-trial tee. Two guarantees keep the off-Modal in-process pool alive:

1. A tee whose log file has closed (its capture context ended, but a
   concurrent job's redirect exit restored ``sys.stdout`` to it) keeps
   forwarding to the primary stream instead of raising.
2. The file capture (global redirect) is only installed inside a Modal
   container (``MODAL_IS_REMOTE=1``), where one job per process makes it
   sound. Off Modal the SDK output is still enabled on the process stdout,
   just never redirected.
"""

from __future__ import annotations

import contextlib
import io
import sys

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


def test_capture_outside_modal_container_streams_sdk_output_without_redirect(
    tmp_path, monkeypatch
):
    """Off Modal: SDK output is enabled on the process stdout, but nothing is
    redirected and no per-trial log file is written."""
    modal = pytest.importorskip("modal")
    monkeypatch.delenv("MODAL_IS_REMOTE", raising=False)
    calls: list[str] = []

    @contextlib.contextmanager
    def fake_enable_output():
        calls.append("enable_output")
        yield _FakeOutputManager(calls)

    monkeypatch.setattr(modal, "enable_output", fake_enable_output)
    stdout_before = sys.stdout

    with _capture_modal_output(tmp_path, EnvironmentType.MODAL) as log_path:
        assert log_path is None
        assert sys.stdout is stdout_before  # no redirect_stdout installed

    assert calls == ["enable_output", "enable_image_logs", "set_timestamps"]
    assert not (tmp_path / "modal-output.log").exists()


class _FakeOutputManager:
    def __init__(self, calls: list[str]) -> None:
        self._calls = calls

    def enable_image_logs(self) -> None:
        self._calls.append("enable_image_logs")

    def set_timestamps(self, enabled: bool) -> None:
        self._calls.append("set_timestamps")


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


def test_overlapping_off_modal_contexts_share_one_output_manager(tmp_path, monkeypatch):
    """A-enter, B-enter, A-exit, B-exit must enable the SDK output once and
    tear it down only when the last context leaves."""
    modal = pytest.importorskip("modal")
    monkeypatch.delenv("MODAL_IS_REMOTE", raising=False)
    events: list[str] = []

    @contextlib.contextmanager
    def fake_enable_output():
        events.append("enter")
        yield _FakeOutputManager([])
        events.append("exit")

    monkeypatch.setattr(modal, "enable_output", fake_enable_output)

    a = _capture_modal_output(tmp_path / "a", EnvironmentType.MODAL)
    b = _capture_modal_output(tmp_path / "b", EnvironmentType.MODAL)
    a.__enter__()
    b.__enter__()
    assert events == ["enter"]
    a.__exit__(None, None, None)
    assert events == ["enter"]  # B still active: manager stays installed
    b.__exit__(None, None, None)
    assert events == ["enter", "exit"]
