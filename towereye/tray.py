"""Find a die of any colour by comparing a frame with a photo of the empty tray.

Only a fallback for dice the blue mask cannot see. It locates a die-shaped
change; it does not make the reading trustworthy, so rolls found this way are
confirmed by a person before they are posted (see RollDesk).
"""
import threading
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from .presence import MIN_DIE_RADIUS
from .topface import die_blob

WIDTH = 640             # working width; the finder never needs full resolution
CHROMA_DELTA = 14       # Lab a/b distance that counts as a different colour
LIGHT_DELTA = 25        # Lab L rise that counts as a different surface
DARK_RATIO = 0.35       # darker than this fraction of the tray = object, not shadow
MIN_COMPACTNESS = 0.6   # contour area / enclosing circle area; hands and arms score lower
MAX_RADIUS_FRAC = 0.095 # of frame width
MAX_OTHER_CHANGE = 0.10 # change outside the die beyond this = hand, or a stale photo
RADIUS_SCALE = 0.88     # the diff outline is ~1.13x the blue mask's radius, which the crops are tuned to
STALE_AFTER = 3         # consecutive cluttered settles before asking for a new photo

Blob = tuple[float, float, float]


class TrayReference:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._image: np.ndarray | None = None
        self._shape: tuple[int, int] | None = None
        self._cluttered = 0
        self.stale = False
        try:
            with np.load(self.path) as data:
                self._image = data["image"]
                self._shape = tuple(int(v) for v in data["shape"])
        except (OSError, ValueError, KeyError):
            pass  # no photo yet, or unreadable: same as none

    @property
    def ready(self) -> bool:
        return self._image is not None

    def state(self) -> dict:
        return {"type": "tray", "ready": self.ready, "stale": self.stale}

    def capture(self, frame: np.ndarray) -> None:
        image, shape = _shrink(frame), frame.shape[:2]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("wb") as f:
            np.savez_compressed(f, image=image, shape=np.array(shape))
        with self._lock:
            self._image, self._shape = image, shape
            self._cluttered, self.stale = 0, False

    def find(self, frame: np.ndarray) -> Blob | None:
        return self._scan(frame)[0]

    def settle(self, frame: np.ndarray) -> tuple[Blob | None, bool]:
        """(die, photo just went stale) for a settled frame. One cluttered
        settle is a hand; several in a row mean the light or camera moved."""
        blob, clutter = self._scan(frame)
        self._cluttered = self._cluttered + 1 if clutter else 0
        newly = self._cluttered >= STALE_AFTER and not self.stale
        if newly:
            self.stale = True
        elif not clutter:
            self.stale = False
        return blob, newly

    def _scan(self, frame: np.ndarray) -> tuple[Blob | None, bool]:
        with self._lock:
            ref, shape = self._image, self._shape
        if ref is None:
            return None, False
        if frame.shape[:2] != shape:
            return None, True  # other camera, resolution or zoom
        mask = _changed(_shrink(frame), ref)
        scale = frame.shape[1] / mask.shape[1]
        h, w = mask.shape
        best, best_score, best_area = None, MIN_COMPACTNESS, 0.0
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            area = cv2.contourArea(contour)
            radius = float(np.sqrt(area / np.pi))
            if radius * scale < MIN_DIE_RADIUS or radius > MAX_RADIUS_FRAC * w:
                continue
            x, y, bw, bh = cv2.boundingRect(contour)
            if x <= 1 or y <= 1 or x + bw >= w - 1 or y + bh >= h - 1:
                continue  # cut off by the frame: a sleeve, or a die we can't read
            _, enclosing = cv2.minEnclosingCircle(contour)
            score = (radius / enclosing) ** 2
            if score > best_score:
                m = cv2.moments(contour)
                best = (m["m10"] / m["m00"] * scale, m["m01"] / m["m00"] * scale,
                        radius * scale * RADIUS_SCALE)
                best_score, best_area = score, area
        clutter = (float(mask.sum()) - best_area) / mask.size > MAX_OTHER_CHANGE
        return (None if clutter else best), clutter


def _shrink(frame: np.ndarray) -> np.ndarray:
    h, w = frame.shape[:2]
    if w > WIDTH:
        frame = cv2.resize(frame, (WIDTH, round(h * WIDTH / w)), interpolation=cv2.INTER_AREA)
    return cv2.GaussianBlur(frame, (5, 5), 0)


def _changed(image: np.ndarray, ref: np.ndarray) -> np.ndarray:
    """1 where the frame shows something other than the empty tray."""
    a, r = image.astype(np.float32) + 4, ref.astype(np.float32) + 4
    # one gain per channel undoes auto-exposure and white-balance shifts
    a = np.clip(a / np.median(a / r, axis=(0, 1)), 1, 400)
    lab_a, lab_r = (cv2.cvtColor(x / 256, cv2.COLOR_BGR2LAB) for x in (a, r))
    chroma = np.hypot(lab_a[..., 1] - lab_r[..., 1], lab_a[..., 2] - lab_r[..., 2])
    light = lab_a[..., 0] - lab_r[..., 0]
    # a shadow is darker at the same colour; only a near-black drop is an object
    dark = (a.sum(axis=2) < DARK_RATIO * r.sum(axis=2)) & (light < -LIGHT_DELTA)
    mask = ((chroma > CHROMA_DELTA) | (light > LIGHT_DELTA) | dark).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))


class RollDesk:
    """Hub requests for the empty-tray photo and for rolls awaiting a person."""

    def __init__(self, tray: TrayReference, logger, latest: Callable[[], np.ndarray | None]):
        self.tray, self.logger, self.latest = tray, logger, latest
        self._lock = threading.Lock()
        self._pending: dict | None = None

    def hold(self, event: dict) -> None:
        """Only the newest roll can be accepted; a new throw replaces it."""
        with self._lock:
            self._pending = event

    def clear(self) -> None:
        self.hold(None)

    def handle(self, msg: dict) -> dict | None:
        kind = msg.get("type")
        if kind == "tray":
            return self.tray.state()
        if kind == "tray_capture":
            return self._capture()
        if kind in ("accept_roll", "reject_roll"):
            with self._lock:
                event = self._pending
                if event is None or event["roll_id"] != msg.get("roll_id"):
                    return None
                self._pending = None
            if kind == "reject_roll":
                self.logger.reject(event["roll_id"])
                return {"type": "rejected", "roll_id": event["roll_id"]}
            self.logger.confirm(event["roll_id"], event["value"])
            return {**event, "type": "result"}
        return None

    def _capture(self) -> dict:
        frame = self.latest()
        if frame is None:
            return {"type": "tray_error", "reason": "no camera picture yet"}
        blob = die_blob(frame)
        if blob is not None and blob[2] <= MAX_RADIUS_FRAC * frame.shape[1]:
            return {"type": "tray_error", "reason": "there's still a die in view - take it out and try again"}
        self.tray.capture(frame)
        return self.tray.state()
