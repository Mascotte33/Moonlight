"""tools/login.py: logs one account in from the profile's accounts file, rotation on or off."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

from moonlight.core.config import BotConfig
from moonlight.scripts.rotation import RotationConfig

_SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "login.py"
_spec = importlib.util.spec_from_file_location("login_tool", _SCRIPT)
assert _spec is not None and _spec.loader is not None
login_tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(login_tool)


def test_the_file_of_a_rotation_that_is_off_is_used() -> None:
    cfg = BotConfig.default()
    cfg.off["rotation"] = RotationConfig(accounts_file=Path("/a/acc.txt"), client_exe=Path("/t/T"))
    rotation = login_tool.rotation_for(cfg, None)
    assert rotation.accounts_file == Path("/a/acc.txt") and rotation.client_exe == Path("/t/T")


def test_accounts_flag_wins() -> None:
    cfg = BotConfig.default()
    cfg.off["rotation"] = RotationConfig(accounts_file=Path("/a/acc.txt"))
    assert login_tool.rotation_for(cfg, Path("/b/other.txt")).accounts_file == Path("/b/other.txt")


def test_no_accounts_file_exits() -> None:
    with pytest.raises(SystemExit, match="no accounts file"):
        login_tool.rotation_for(BotConfig.default(), None)


class _Backend:
    def __init__(self) -> None:
        self.released = 0

    def release_all(self) -> None:
        self.released += 1


class _Capture:
    closed = False

    def __init__(self, **_kw: Any) -> None:
        pass

    def close(self) -> None:
        _Capture.closed = True


def _main(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], fail: Exception | None = None
) -> dict[str, Any]:
    import moonlight.perception.capture as capture_mod

    seen: dict[str, Any] = {}
    backend = _Backend()
    cfg = BotConfig.default()
    cfg.off["rotation"] = RotationConfig(accounts_file=Path("/a/acc.txt"))

    def log_in(
        rotation: RotationConfig, _capture: Any, _backend: Any, _log: Any, account: int
    ) -> None:
        seen.update(file=rotation.accounts_file, account=account)
        if fail is not None:
            raise fail

    _Capture.closed = False
    monkeypatch.setattr(login_tool, "load_real_config", lambda: cfg)
    monkeypatch.setattr(login_tool, "make_backend", lambda _c, _h: backend)
    monkeypatch.setattr(login_tool, "log_in", log_in)
    monkeypatch.setattr(capture_mod, "ScreenCapture", _Capture)
    seen["backend"] = backend
    if fail is None:
        login_tool.main(argv)
    else:
        with pytest.raises(SystemExit, match=str(fail)):
            login_tool.main(argv)
    return seen


def test_the_first_account_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _main(monkeypatch, [])
    assert seen["account"] == 0 and seen["file"] == Path("/a/acc.txt")
    assert seen["backend"].released == 1 and _Capture.closed


def test_account_counts_from_one(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _main(monkeypatch, ["--account", "3"])["account"] == 2


def test_a_failed_login_exits_and_still_lets_go(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _main(monkeypatch, [], fail=RuntimeError("login: the game did not show"))
    assert seen["backend"].released == 1 and _Capture.closed
