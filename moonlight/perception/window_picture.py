"""The client window's own picture on Linux, as the desktop keeps it in memory.

A grab of the screen can catch the desktop halfway through drawing the client: part
of it is missing and the wallpaper shows through. 14 of 485 live grabs did (2027-01-02),
and one of them paused the bot among monsters until he died (2026-12-31). The window's
own picture had none in 485, and takes 2.5 ms instead of 3.3.
"""

from __future__ import annotations

import importlib
import logging
import threading
import time
from typing import Any

import numpy as np

__all__ = ["WindowPicture"]

logger = logging.getLogger(__name__)

RETRY_SECONDS = 1.0  # after a failed grab the screen is used this long
_ALL_PLANES = 0xFFFFFFFF


class WindowPicture:
    """Reads parts of a window's picture; None whenever it cannot (grab the screen then).

    The picture is asked for anew at every grab: an old one freezes when the window is
    resized or hidden, and a frozen health bar would never be healed.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._display: Any = None
        self._shm: Any = None
        self._frames: dict[int, int] = {}  # window -> the window manager's frame around it
        self._retry_at = float("-inf")
        self._failed = ""
        self._closed = False

    def grab(self, wid: int, x: int, y: int, width: int, height: int) -> np.ndarray | None:
        """BGRA ``(height, width, 4)`` at *x*, *y* of window *wid*, or None."""
        with self._lock:
            if self._closed or time.monotonic() < self._retry_at:
                return None
            try:
                picture = self._grab(wid, x, y, width, height)
            except Exception as error:  # noqa: BLE001 - no compositor, window gone, resized
                self._frames.pop(wid, None)
                self._retry_at = time.monotonic() + RETRY_SECONDS
                if str(error) != self._failed:
                    self._failed = str(error)
                    logger.warning("window picture: %s, grabbing the screen instead", error)
                return None
            if self._failed:
                self._failed = ""
                logger.info("window picture: reads again")
            return picture

    def _grab(self, wid: int, x: int, y: int, width: int, height: int) -> np.ndarray:
        from Xlib.error import CatchError

        xcb: Any = importlib.import_module("mss.linux.xcb")
        self._connect()
        window = self._display.create_resource_object("window", wid)
        frame = self._frame_of(window)
        size, offset = window.get_geometry(), frame.translate_coords(window, 0, 0)
        if x < 0 or y < 0 or x + width > size.width or y + height > size.height:
            raise ValueError(f"{width}x{height} at {x},{y} is outside {size.width}x{size.height}")
        failed = CatchError()
        pixmap = frame.composite_name_window_pixmap(onerror=failed)
        try:
            self._display.sync()  # the other connection may only use it once it exists
            if failed.get_error() is not None:
                raise RuntimeError("the desktop keeps no picture of it")
            xcb.shm_get_image(
                self._shm.conn,
                xcb.Drawable(pixmap.id),
                offset.x + x,
                offset.y + y,
                width,
                height,
                _ALL_PLANES,
                xcb.ImageFormat.ZPixmap,
                self._shm._shmseg,
                0,
            )
            with memoryview(self._shm._buf) as shared:
                data = bytearray(shared[: width * height * 4])
        finally:
            pixmap.free(onerror=CatchError())
        return np.frombuffer(data, np.uint8).reshape(height, width, 4)

    def _connect(self) -> None:
        if self._display is None:
            from mss.linux.xshmgetimage import MSSImplXShmGetImage
            from Xlib import display
            from Xlib.ext import composite  # noqa: F401 - adds composite_name_window_pixmap

            self._display, self._shm = display.Display(), MSSImplXShmGetImage()
        if self._shm._buf is None:
            raise RuntimeError("no shared memory with the X server")

    def _frame_of(self, window: Any) -> Any:
        """The top window around *window*: the one the desktop keeps a picture of."""
        root = self._display.screen().root.id
        if window.id not in self._frames:
            top = window
            while (parent := top.query_tree().parent) and parent.id != root:
                top = parent
            self._frames[window.id] = top.id
        return self._display.create_resource_object("window", self._frames[window.id])

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for connection in (self._shm, self._display):
                try:
                    if connection is not None:
                        connection.close()
                except Exception:  # noqa: BLE001 - closing must not stop the shutdown
                    logger.debug("window picture: close failed", exc_info=True)
            self._shm = self._display = None
