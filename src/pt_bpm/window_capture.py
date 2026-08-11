from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import time

import cv2
import numpy as np


class WindowCaptureError(RuntimeError):
    pass


if os.name == "nt":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    class _Rect(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG),
            ("top", wintypes.LONG),
            ("right", wintypes.LONG),
            ("bottom", wintypes.LONG),
        ]

    class _BitmapInfoHeader(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD),
            ("width", wintypes.LONG),
            ("height", wintypes.LONG),
            ("planes", wintypes.WORD),
            ("bit_count", wintypes.WORD),
            ("compression", wintypes.DWORD),
            ("size_image", wintypes.DWORD),
            ("x_pixels_per_meter", wintypes.LONG),
            ("y_pixels_per_meter", wintypes.LONG),
            ("colors_used", wintypes.DWORD),
            ("colors_important", wintypes.DWORD),
        ]

    class _RgbQuad(ctypes.Structure):
        _fields_ = [
            ("blue", ctypes.c_ubyte),
            ("green", ctypes.c_ubyte),
            ("red", ctypes.c_ubyte),
            ("reserved", ctypes.c_ubyte),
        ]

    class _BitmapInfo(ctypes.Structure):
        _fields_ = [("header", _BitmapInfoHeader), ("colors", _RgbQuad * 1)]

    _enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    _user32.EnumWindows.argtypes = [_enum_proc_type, wintypes.LPARAM]
    _user32.EnumWindows.restype = wintypes.BOOL
    _user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _user32.GetWindowTextLengthW.restype = ctypes.c_int
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsWindowVisible.restype = wintypes.BOOL
    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.IsIconic.restype = wintypes.BOOL
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_Rect)]
    _user32.GetWindowRect.restype = wintypes.BOOL
    _user32.GetWindowDC.argtypes = [wintypes.HWND]
    _user32.GetWindowDC.restype = wintypes.HDC
    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int
    _user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    _user32.PrintWindow.restype = wintypes.BOOL

    _gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    _gdi32.CreateCompatibleDC.restype = wintypes.HDC
    _gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    _gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    _gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    _gdi32.SelectObject.restype = wintypes.HGDIOBJ
    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _gdi32.DeleteObject.restype = wintypes.BOOL
    _gdi32.DeleteDC.argtypes = [wintypes.HDC]
    _gdi32.DeleteDC.restype = wintypes.BOOL
    _gdi32.GetDIBits.argtypes = [
        wintypes.HDC,
        wintypes.HBITMAP,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.LPVOID,
        ctypes.POINTER(_BitmapInfo),
        wintypes.UINT,
    ]
    _gdi32.GetDIBits.restype = ctypes.c_int


def _find_window(title: str) -> int:
    if os.name != "nt":
        raise WindowCaptureError("PaperTracker window capture is only available on Windows")
    exact: list[int] = []
    partial: list[int] = []

    @_enum_proc_type
    def callback(hwnd: int, _parameter: int) -> bool:
        if not _user32.IsWindowVisible(hwnd):
            return True
        length = _user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buffer, len(buffer))
        window_title = buffer.value
        if window_title.casefold() == title.casefold():
            exact.append(int(hwnd))
        elif title.casefold() in window_title.casefold():
            partial.append(int(hwnd))
        return True

    if not _user32.EnumWindows(callback, 0):
        raise WindowCaptureError("could not enumerate Windows windows")
    matches = exact or partial
    if not matches:
        raise WindowCaptureError(f"window not found: {title}")
    return matches[0]


def detect_papertracker_preview(frame: np.ndarray) -> tuple[int, int, int, int]:
    """Find the approximately square magenta camera-preview panel."""
    height, width = frame.shape[:2]
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    magenta = cv2.inRange(hsv, (135, 80, 90), (179, 255, 255))
    contours, _ = cv2.findContours(magenta, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    candidates: list[tuple[float, tuple[int, int, int, int]]] = []
    for contour in contours:
        x, y, box_width, box_height = cv2.boundingRect(contour)
        side = min(box_width, box_height)
        ratio = box_width / box_height
        if not 0.82 <= ratio <= 1.18:
            continue
        if not max(90, 0.12 * height) <= side <= 0.45 * height:
            continue
        if not 0.07 * width <= x <= 0.40 * width or y > 0.48 * height:
            continue
        expected_x = 0.12 * width
        expected_y = 0.07 * height
        distance_penalty = abs(x - expected_x) + abs(y - expected_y)
        score = box_width * box_height - 20.0 * distance_penalty
        candidates.append((score, (x, y, box_width, box_height)))
    if not candidates:
        raise WindowCaptureError(
            "PaperTracker camera preview could not be detected; open the face/eye tracking page"
        )
    _, (x, y, box_width, box_height) = max(candidates, key=lambda candidate: candidate[0])
    inset = max(2, round(min(box_width, box_height) * 0.01))
    return x + inset, y + inset, box_width - 2 * inset, box_height - 2 * inset


class PaperTrackerPreviewCapture:
    """Capture only PaperTracker's own window and return its camera preview."""

    def __init__(self, *, title: str = "PaperTracker", fps: float = 30.0) -> None:
        if fps <= 0:
            raise ValueError("capture FPS must be positive")
        self.title = title
        self.fps = fps
        self._hwnd = _find_window(title)
        self._width = 0
        self._height = 0
        self._window_dc = None
        self._memory_dc = None
        self._bitmap = None
        self._previous_object = None
        self._buffer = None
        self._bitmap_info = None
        self._preview_rect: tuple[int, int, int, int] | None = None
        self._next_frame_time = time.perf_counter()

    def _window_size(self) -> tuple[int, int]:
        if _user32.IsIconic(self._hwnd):
            raise WindowCaptureError("PaperTracker is minimized; restore its window before capture")
        rect = _Rect()
        if not _user32.GetWindowRect(self._hwnd, ctypes.byref(rect)):
            raise WindowCaptureError("could not read PaperTracker window bounds")
        return rect.right - rect.left, rect.bottom - rect.top

    def _destroy_surface(self) -> None:
        if self._memory_dc and self._previous_object:
            _gdi32.SelectObject(self._memory_dc, self._previous_object)
        if self._bitmap:
            _gdi32.DeleteObject(self._bitmap)
        if self._memory_dc:
            _gdi32.DeleteDC(self._memory_dc)
        if self._window_dc:
            _user32.ReleaseDC(self._hwnd, self._window_dc)
        self._window_dc = None
        self._memory_dc = None
        self._bitmap = None
        self._previous_object = None
        self._buffer = None
        self._bitmap_info = None
        self._width = 0
        self._height = 0

    def _ensure_surface(self) -> None:
        width, height = self._window_size()
        if width == self._width and height == self._height and self._memory_dc:
            return
        self._destroy_surface()
        self._window_dc = _user32.GetWindowDC(self._hwnd)
        if not self._window_dc:
            raise WindowCaptureError("could not get PaperTracker window DC")
        self._memory_dc = _gdi32.CreateCompatibleDC(self._window_dc)
        self._bitmap = _gdi32.CreateCompatibleBitmap(self._window_dc, width, height)
        if not self._memory_dc or not self._bitmap:
            self._destroy_surface()
            raise WindowCaptureError("could not allocate PaperTracker capture surface")
        self._previous_object = _gdi32.SelectObject(self._memory_dc, self._bitmap)
        self._buffer = (ctypes.c_ubyte * (width * height * 4))()
        self._bitmap_info = _BitmapInfo()
        self._bitmap_info.header.size = ctypes.sizeof(_BitmapInfoHeader)
        self._bitmap_info.header.width = width
        self._bitmap_info.header.height = -height  # top-down DIB
        self._bitmap_info.header.planes = 1
        self._bitmap_info.header.bit_count = 32
        self._bitmap_info.header.compression = 0  # BI_RGB
        self._width = width
        self._height = height
        self._preview_rect = None

    def _capture_window(self) -> np.ndarray:
        self._ensure_surface()
        # PW_RENDERFULLCONTENT asks DWM-aware applications to render the full
        # target window. No desktop pixels or other windows are captured.
        if not _user32.PrintWindow(self._hwnd, self._memory_dc, 2):
            raise WindowCaptureError("PrintWindow failed for PaperTracker")
        lines = _gdi32.GetDIBits(
            self._memory_dc,
            self._bitmap,
            0,
            self._height,
            self._buffer,
            ctypes.byref(self._bitmap_info),
            0,
        )
        if lines != self._height:
            raise WindowCaptureError("could not read PaperTracker capture bitmap")
        bgra = np.frombuffer(self._buffer, dtype=np.uint8).reshape(self._height, self._width, 4)
        return bgra[:, :, :3].copy()

    def read(self) -> tuple[bool, np.ndarray]:
        wait = self._next_frame_time - time.perf_counter()
        if wait > 0:
            time.sleep(wait)
        frame = self._capture_window()
        if self._preview_rect is None:
            self._preview_rect = detect_papertracker_preview(frame)
        x, y, width, height = self._preview_rect
        preview = frame[y : y + height, x : x + width].copy()
        self._next_frame_time = max(self._next_frame_time + 1.0 / self.fps, time.perf_counter())
        return True, preview

    def get(self, property_id: int) -> float:
        if property_id == cv2.CAP_PROP_FPS:
            return self.fps
        return 0.0

    def release(self) -> None:
        self._destroy_surface()

    def __enter__(self) -> "PaperTrackerPreviewCapture":
        return self

    def __exit__(self, *_args: object) -> None:
        self.release()
