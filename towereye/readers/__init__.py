"""Reader protocol, value parsing, and the cheapest-first reader chain."""
from dataclasses import dataclass
from typing import Callable, Protocol

import numpy as np


@dataclass
class Reading:
    value: int
    confidence: float
    reader: str


class Reader(Protocol):
    name: str

    def read(self, frame: np.ndarray) -> Reading | None: ...


def parse_die_value(text: str) -> int | None:
    """Parse OCR/LLM output into a die value 1-20, tolerating 6./9_ marks."""
    cleaned = text.strip().strip("._,")
    if not cleaned.isdigit() or cleaned.startswith("0"):
        return None  # leading zero = upside-down read (01 is a flipped 10)
    value = int(cleaned)
    return value if 1 <= value <= 20 else None


# Crop scales tried in order when the default crop yields no confident read:
# a touch wider (recovers digits clipped by an off-center window) and a touch
# tighter (sheds adjacent-face fragments). 0.75 stays first: it is the
# validated default and both alternates lose answers when used alone.
CROP_SCALES = (0.75, 0.85, 0.68)


class ReaderChain:
    def __init__(self, readers: list[Reader], min_confidence: float = 0.5,
                 crop_scales: tuple[float, ...] = CROP_SCALES,
                 faces: Callable[[], int | None] = lambda: None):
        self.readers = readers
        self.min_confidence = min_confidence
        self.crop_scales = crop_scales
        # face count of the selected die (None = auto); a reading above it is
        # impossible (a d8 never shows 17), so it is dropped like a weak guess
        self.faces = faces

    def _read_crop(self, crop: np.ndarray) -> Reading | None:
        faces = self.faces()
        for reader in self.readers:
            reading = reader.read(crop)
            if reading is None or reading.confidence < self.min_confidence:
                continue
            if faces is not None and reading.value > faces:
                continue
            return reading
        return None

    def read(self, frame: np.ndarray) -> Reading | None:
        """Confident reading or None; every reader gets every crop variant
        before we give up on a frame. Low-confidence guesses are never
        returned: a wrong number in chat is worse than asking for a reroll."""
        from ..topface import topface_crop

        cropped = False
        for scale in self.crop_scales:
            crop = topface_crop(frame, scale)
            if crop is None:
                continue
            cropped = True
            reading = self._read_crop(crop)
            if reading is not None:
                return reading
        if cropped:
            return None
        return self._read_crop(frame)  # no die blob: let readers see everything

    def read_agreed(self, frame: np.ndarray, blob: tuple[float, float, float]) -> Reading | None:
        """Read a die the blue mask can't see. The keypoint reader and the
        recentring step both assume a blue body, so this is OCR on plain crops.
        Alone, OCR got 4 of 26 confident answers wrong on known rolls; asking
        every crop scale to agree left 17 right and 0 wrong (2026-12-27)."""
        from ..topface import _window

        reader = next((r for r in self.readers if r.name == "apple_vision"), None)
        if reader is None:
            return None
        readings = []
        for scale in self.crop_scales:
            crop = _window(frame, *blob, scale)
            reading = reader.read(crop) if crop.size else None
            if reading is None or reading.confidence < self.min_confidence:
                return None
            if readings and reading.value != readings[0].value:
                return None
            readings.append(reading)
        faces = self.faces()
        if faces is not None and readings[0].value > faces:
            return None
        return Reading(readings[0].value, min(r.confidence for r in readings), "apple_vision_agreed")
