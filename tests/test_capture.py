"""Unit tests for moonlight.perception.capture.

All tests are platform-independent: Win32 window APIs, ``mss`` and ``dxcam``
are mocked so the suite runs in CI (Linux) without a display, a Tibia window,
or the optional dxcam package. The one behaviour that is genuinely
platform-specific (dxcam availability) is guarded with ``skipif``.
"""

from __future__ import annotations

import sys

import numpy as np
import pytest

from moonlight.perception.capture import CaptureError, ScreenCapture, WindowNotFoundError

_IS_WINDOWS = sys.platform == "win32"


class TestConstruction:
    """Backend selection and construction validation."""

    def test_default_backend_is_mss(self) -> None:
        assert ScreenCapture().backend == "mss"

    def test_custom_window_title(self) -> None:
        assert ScreenCapture(window_title="My Game").window_title == "My Game"

    def test_unknown_backend_raises(self) -> None:
        with pytest.raises(CaptureError):
            ScreenCapture(backend="bogus")

    @pytest.mark.skipif(_IS_WINDOWS, reason="dxcam is allowed on Windows")
    def test_dxcam_backend_rejected_off_windows(self) -> None:
        with pytest.raises(CaptureError):
            ScreenCapture(backend="dxcam")

    @pytest.mark.skipif(not _IS_WINDOWS, reason="dxcam backend only on Windows")
    def test_dxcam_backend_allowed_on_windows(self) -> None:
        assert ScreenCapture(backend="dxcam").backend == "dxcam"


class TestCaptureRegion:
    """Low-level region capture and BGRA -> RGB conversion."""

    def setup_method(self) -> None:
        self.cap = ScreenCapture()

    def _mock_mss(self, bgra: np.ndarray) -> None:
        import unittest.mock as mock

        fake = mock.MagicMock()
        fake.grab.return_value = bgra
        self.cap._sct = fake

    def test_returns_rgb_shape(self) -> None:
        self._mock_mss(np.zeros((48, 64, 4), dtype=np.uint8))
        frame = self.cap.capture_region(0, 0, 64, 48)
        assert frame.shape == (48, 64, 3)
        assert frame.dtype == np.uint8

    def test_bgra_to_rgb_channel_order(self) -> None:
        bgra = np.zeros((4, 4, 4), dtype=np.uint8)
        bgra[0, 0] = (10, 20, 30, 255)  # B, G, R, A
        self._mock_mss(bgra)
        frame = self.cap.capture_region(0, 0, 4, 4)
        # RGB should be R=30, G=20, B=10 (not the input BGR order).
        assert frame[0, 0].tolist() == [30, 20, 10]

    def test_region_passed_to_mss(self) -> None:
        import unittest.mock as mock

        fake = mock.MagicMock()
        fake.grab.return_value = np.zeros((2, 2, 4), dtype=np.uint8)
        self.cap._sct = fake
        self.cap.capture_region(5, 7, 64, 48)
        fake.grab.assert_called_once_with({"left": 5, "top": 7, "width": 64, "height": 48})

    @pytest.mark.parametrize(
        "x, y, w, h",
        [(0, 0, 0, 10), (0, 0, 10, 0), (0, 0, -1, 10), (0, 0, 10, -5)],
    )
    def test_invalid_region_raises(self, x: int, y: int, w: int, h: int) -> None:
        with pytest.raises(CaptureError):
            self.cap.capture_region(x, y, w, h)


class TestGetFrame:
    """High-level get_frame: window lookup, fallback, and errors."""

    def test_uses_last_rect_when_window_gone(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import unittest.mock as mock

        cap = ScreenCapture()
        monkeypatch.setattr(cap, "get_window_rect", mock.MagicMock(return_value=None))
        cap._last_rect = (10, 20, 100, 50)
        mock_frame = np.zeros((50, 100, 3), dtype=np.uint8)
        mock_capture = mock.MagicMock(return_value=mock_frame)
        monkeypatch.setattr(cap, "capture_region", mock_capture)
        frame = cap.get_frame()
        assert frame.shape == (50, 100, 3)
        mock_capture.assert_called_once_with(10, 20, 100, 50)

    def test_regions_grab_only_those_rects_into_window_sized_frame(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """P2: one grab of the regions' bounding box (clipped), black elsewhere."""
        cap = ScreenCapture()
        monkeypatch.setattr(cap, "get_window_rect", lambda: (100, 200, 80, 60))
        calls: list[tuple[int, int, int, int]] = []

        def grab(x: int, y: int, w: int, h: int) -> np.ndarray:
            calls.append((x, y, w, h))
            bgra = np.empty((h, w, 4), dtype=np.uint8)
            bgra[...] = (1, 2, 3, 255)  # blue, green, red, alpha as mss gives them
            return bgra

        monkeypatch.setattr(cap, "_grab_raw", grab)
        frame = cap.get_frame(regions=[(5, 10, 20, 4), (70, 50, 30, 30), (500, 0, 5, 5)])
        assert frame.shape == (60, 80, 3)
        # Window-relative -> screen; the second rect is clipped, the third is off-window.
        assert calls == [(105, 210, 75, 50)]
        assert (frame[10:60, 5:80] == (3, 2, 1)).all()  # RGB
        assert int(frame.sum()) == 6 * 75 * 50
        calls.clear()
        assert not cap.get_frame(regions=[(500, 0, 5, 5)]).any() and calls == []

    def test_raises_when_window_never_found(self, monkeypatch: pytest.MonkeyPatch) -> None:
        cap = ScreenCapture()
        monkeypatch.setattr(cap, "get_window_rect", lambda: None)
        cap._last_rect = None
        with pytest.raises(WindowNotFoundError):
            cap.get_frame()

    def test_updates_stats_on_success(self, monkeypatch: pytest.MonkeyPatch) -> None:
        cap = ScreenCapture()
        monkeypatch.setattr(cap, "get_window_rect", lambda: None)
        cap._last_rect = (0, 0, 100, 50)
        monkeypatch.setattr(
            cap,
            "capture_region",
            lambda x, y, w, h: np.zeros((50, 100, 3), dtype=np.uint8),
        )
        cap.get_frame()
        stats = cap.get_stats()
        assert stats["frames_captured"] == 1
        assert stats["new_frames"] == 1
        assert stats["window_found"] is False


class TestDxcamStaleFrame:
    """dxcam 'no new frame' handling: reuse the last captured frame.

    We drive ``_grab_dxcam`` with a mocked camera so this runs anywhere,
    without dxcam installed.
    """

    def _cap_with_cam(self, monkeypatch: pytest.MonkeyPatch, cam: object) -> ScreenCapture:
        """*cam* on every monitor: the main 2560x1440 one and a 1680x1050 one left of it."""
        import types

        def monitor(left: int, top: int, right: int, bottom: int) -> object:
            box = types.SimpleNamespace(left=left, top=top, right=right, bottom=bottom)
            return types.SimpleNamespace(desc=types.SimpleNamespace(DesktopCoordinates=box))

        factory = types.SimpleNamespace(
            outputs=[[monitor(0, 0, 2560, 1440), monitor(-1680, 2, 0, 1052)]]
        )
        mod = types.SimpleNamespace(create=lambda **kw: cam, __factory=factory)
        mod.__dict__["__factory"] = factory
        cap = ScreenCapture()
        monkeypatch.setattr(cap, "_load_dxcam", lambda: mod)
        return cap

    def test_a_window_on_the_left_monitor_is_grabbed_there(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import unittest.mock as mock

        cam = mock.MagicMock()
        cam.grab.return_value = np.zeros((1027, 1680, 3), dtype=np.uint8)
        cap = self._cap_with_cam(monkeypatch, cam)
        cap._grab_dxcam((-1680, 25, 1680, 1027))
        # bot.log 2026-11-04: "Region should be in 2560x1440"
        cam.grab.assert_called_once_with(region=(0, 23, 1680, 1050), new_frame_only=True)
        assert cap._dxcam_output == 1

    def test_a_window_across_two_monitors_is_an_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import unittest.mock as mock

        cap = self._cap_with_cam(monkeypatch, mock.MagicMock())
        with pytest.raises(CaptureError, match="not on one monitor"):
            cap._grab_dxcam((-500, 25, 1680, 1027))

    def test_new_frame_path(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import unittest.mock as mock

        cam = mock.MagicMock()
        frame1 = np.zeros((100, 200, 3), dtype=np.uint8)
        cam.grab.return_value = frame1
        cap = self._cap_with_cam(monkeypatch, cam)

        frame, is_new = cap._grab_dxcam((0, 0, 200, 100))
        assert is_new is True
        assert frame is cap._last_frame
        # dxcam region is (left, top, right, bottom).
        cam.grab.assert_called_once_with(region=(0, 0, 200, 100), new_frame_only=True)

    def test_reuses_last_frame_when_none_returned(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import unittest.mock as mock

        cam = mock.MagicMock()
        frame1 = np.zeros((100, 200, 3), dtype=np.uint8)
        frame1[0, 0] = (1, 2, 3)
        cam.grab.side_effect = [frame1, None, None]
        cap = self._cap_with_cam(monkeypatch, cam)

        f1, n1 = cap._grab_dxcam((0, 0, 200, 100))
        f2, n2 = cap._grab_dxcam((0, 0, 200, 100))
        f3, n3 = cap._grab_dxcam((0, 0, 200, 100))
        assert n1 is True
        assert n2 is False
        assert n3 is False
        # Stale frames are the same array as the first capture.
        assert f2 is f1
        assert f3 is f1

    def test_no_frame_ever_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import unittest.mock as mock

        cam = mock.MagicMock()
        cam.grab.return_value = None
        cap = self._cap_with_cam(monkeypatch, cam)
        with pytest.raises(CaptureError):
            cap._grab_dxcam((0, 0, 200, 100))


class TestDxcamSingleRelease:
    """dxcam's release methods drop COM pointers without calling Release()."""

    def test_release_leaves_the_one_release_to_comtypes(self) -> None:
        import types
        import unittest.mock as mock

        pytest.importorskip("dxcam")
        from dxcam.core.dxgi_duplicator import DXGIDuplicator
        from dxcam.core.stagesurf import StageSurface

        from moonlight.perception.capture import _stop_dxcam_double_release

        _stop_dxcam_double_release()
        texture = mock.MagicMock()
        surface = types.SimpleNamespace(width=10, height=10, texture=texture, interface=object())
        StageSurface.release(surface)
        assert (surface.texture, surface.interface, surface.width) == (None, None, 0)
        texture.Release.assert_not_called()

        com_duplicator = mock.MagicMock()
        release_frame = mock.MagicMock()
        duplicator = types.SimpleNamespace(duplicator=com_duplicator, release_frame=release_frame)
        DXGIDuplicator.release(duplicator)
        assert duplicator.duplicator is None
        release_frame.assert_called_once_with()
        com_duplicator.Release.assert_not_called()


class TestStats:
    """get_stats() structure and update behaviour."""

    def test_initial_stats(self) -> None:
        cap = ScreenCapture()
        stats = cap.get_stats()
        assert stats["backend"] == "mss"
        assert stats["frames_captured"] == 0
        assert stats["fps"] == 0.0
        assert stats["avg_frame_time_ms"] == 0.0
        assert stats["last_frame_time_ms"] is None
        assert stats["window_found"] is False
        assert stats["window_rect"] is None

    def test_fps_positive_over_multiple_frames(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import time

        cap = ScreenCapture()
        monkeypatch.setattr(cap, "get_window_rect", lambda: None)
        cap._last_rect = (0, 0, 32, 32)
        monkeypatch.setattr(
            cap,
            "capture_region",
            lambda x, y, w, h: np.zeros((32, 32, 3), dtype=np.uint8),
        )
        for _ in range(5):
            cap.get_frame()
            time.sleep(0.005)
        stats = cap.get_stats()
        assert stats["frames_captured"] == 5
        fps = stats["fps"]
        assert isinstance(fps, (int, float))
        assert fps > 0.0


class TestLifecycle:
    """Context manager and close() semantics."""

    def test_context_manager_closes(self) -> None:
        with ScreenCapture() as cap:
            pass
        assert cap._closed is True

    def test_close_is_idempotent(self) -> None:
        cap = ScreenCapture()
        cap.close()
        cap.close()  # must not raise
        assert cap._closed is True

    def test_get_frame_after_close_raises(self) -> None:
        cap = ScreenCapture()
        cap.close()
        with pytest.raises(CaptureError):
            cap.get_frame()


class TestGameArea:
    """The window rect is the game area, not the outer window."""

    def test_origin_skips_title_bar_and_borders(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import ctypes
        from types import SimpleNamespace

        from moonlight.window import Win32Windows

        # Outer window at (100, 50); 8 px borders, 31 px title bar; game area 800x600.
        def get_client_rect(_hwnd: object, ref: object) -> bool:
            rect = ref._obj  # type: ignore[attr-defined]
            rect.left, rect.top, rect.right, rect.bottom = 0, 0, 800, 600
            return True

        def client_to_screen(_hwnd: object, ref: object) -> bool:
            point = ref._obj  # type: ignore[attr-defined]
            point.x, point.y = point.x + 108, point.y + 81
            return True

        user32 = SimpleNamespace(GetClientRect=get_client_rect, ClientToScreen=client_to_screen)
        monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user32), raising=False)

        assert Win32Windows().rect(1) == (108, 81, 800, 600)


# doc: docs/prs/scripts-page.md#test-now
def test_focus_window_is_false_when_the_window_is_not_there() -> None:
    from moonlight.perception.capture import focus_window

    assert focus_window("no such window 4c1d") is False


class TestOwnPicture:
    """2027-01-02: 14 of 485 screen grabs caught the desktop mid-redraw, the own picture none."""

    def _cap(self, monkeypatch: pytest.MonkeyPatch, in_front: bool, own: object) -> ScreenCapture:
        cap = ScreenCapture(own_picture=True)
        monkeypatch.setattr(cap, "get_window_rect", lambda: (100, 200, 80, 60))
        monkeypatch.setattr(cap, "is_focused", lambda: in_front)
        monkeypatch.setattr(cap, "_grab_raw", lambda x, y, w, h: np.full((h, w, 4), 9, np.uint8))
        monkeypatch.setattr(cap._picture, "grab", own)
        cap._hwnd = 7
        return cap

    @pytest.mark.parametrize("regions", [None, [(5, 10, 20, 4)]])
    @pytest.mark.parametrize(
        ("in_front", "readable", "seen"), [(True, True, 3), (False, True, 9), (True, False, 9)]
    )
    def test_it_is_read_in_front_and_the_screen_otherwise(
        self,
        monkeypatch: pytest.MonkeyPatch,
        regions: list[tuple[int, int, int, int]] | None,
        in_front: bool,
        readable: bool,
        seen: int,
    ) -> None:
        def own(wid: int, x: int, y: int, w: int, h: int) -> np.ndarray | None:
            assert wid == 7 and (x, y) == ((0, 0) if regions is None else (5, 10))
            return np.full((h, w, 4), 3, np.uint8) if readable else None

        frame = self._cap(monkeypatch, in_front, own).get_frame(regions)
        assert frame.shape == (60, 80, 3) and frame[11, 6].tolist() == [seen] * 3

    def test_a_failed_picture_waits_before_it_is_tried_again(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from moonlight.perception import window_picture

        now, tries = [0.0], []
        monkeypatch.setattr("moonlight.perception.window_picture.time.monotonic", lambda: now[0])
        picture = window_picture.WindowPicture()

        def fail(*_: int) -> np.ndarray:
            tries.append(now[0])
            raise RuntimeError("gone")

        monkeypatch.setattr(picture, "_grab", fail)
        assert picture.grab(1, 0, 0, 5, 5) is None and picture.grab(1, 0, 0, 5, 5) is None
        now[0] = window_picture.RETRY_SECONDS
        assert picture.grab(1, 0, 0, 5, 5) is None
        assert tries == [0.0, window_picture.RETRY_SECONDS]
