import cv2
import numpy as np
import pytest

from towereye.cli import run_watch
from towereye.readers import Reading, ReaderChain
from towereye.settle import SettleDetector
from towereye.tray import RollDesk, TrayReference

RED, GREEN, BLACK, BLUE = (40, 40, 200), (60, 160, 60), (12, 12, 12), (255, 120, 100)
W, H = 1280, 720


def _tray(level=60):
    return np.full((H, W, 3), level, np.uint8)


def _with_die(color, x=600, y=360, level=60, r=60):
    f = _tray(level)
    cv2.circle(f, (x, y), r, color, -1)
    return f


@pytest.fixture
def tray(tmp_path):
    t = TrayReference(tmp_path / "tray.npz")
    t.capture(_tray())
    return t


class Ocr:
    name = "apple_vision"

    def __init__(self, *values):
        self.values = list(values)

    def read(self, crop):
        value = self.values.pop(0) if len(self.values) > 1 else self.values[0]
        return None if value is None else Reading(value, 1.0, self.name)


class Logger:
    def __init__(self):
        self.confirmed, self.rejected, self.n = [], [], 0

    def log(self, frame, reading, context=None):
        self.n += 1
        return f"r{self.n}"

    def confirm(self, roll_id, value):
        self.confirmed.append((roll_id, value))

    def reject(self, roll_id):
        self.rejected.append(roll_id)


@pytest.mark.parametrize("color", [RED, GREEN, (230, 230, 230)])
def test_finds_dice_of_any_colour(tray, color):
    x, y, r = tray.find(_with_die(color))
    assert abs(x - 600) < 5 and abs(y - 360) < 5 and 45 < r < 65


def test_empty_tray_and_exposure_shift_find_nothing(tray):
    assert tray.find(_tray()) is None
    assert tray.find(_tray(95)) is None


def test_finds_die_after_exposure_shift(tray):
    assert tray.find(_with_die(RED, level=90)) is not None


def test_shadow_is_not_a_die_but_black_die_on_light_tray_is(tmp_path):
    t = TrayReference(tmp_path / "t.npz")
    t.capture(_tray(200))
    assert t.find(_with_die((120, 120, 120), level=200)) is None
    assert t.find(_with_die(BLACK, level=200)) is not None


def test_arm_is_not_a_die(tray):
    f = _tray()
    cv2.rectangle(f, (0, 300), (700, 420), (150, 170, 220), -1)
    assert tray.find(f) is None


def test_other_frame_size_never_matches(tray):
    assert tray.find(np.zeros((1080, 1920, 3), np.uint8)) is None


def test_photo_survives_restart_and_bad_file_means_none(tray, tmp_path):
    again = TrayReference(tray.path)
    assert again.ready and again.find(_with_die(RED)) is not None
    (tmp_path / "bad.npz").write_bytes(b"nope")
    assert not TrayReference(tmp_path / "bad.npz").ready


def test_goes_stale_once_after_repeated_clutter_and_recapture_clears_it(tray):
    f = _tray()
    f[:, : W // 3] = (0, 0, 220)
    assert [tray.settle(f)[1] for _ in range(4)] == [False, False, True, False]
    assert tray.stale
    tray.capture(f)
    assert not tray.stale


def test_agreement_required_from_every_crop():
    blob, frame = (600, 360, 55), _with_die(RED)
    assert ReaderChain([Ocr(17)]).read_agreed(frame, blob).value == 17
    assert ReaderChain([Ocr(17, 17, 7)]).read_agreed(frame, blob) is None
    assert ReaderChain([Ocr(17, None, 17)]).read_agreed(frame, blob) is None
    assert ReaderChain([Ocr(17)], faces=lambda: 8).read_agreed(frame, blob) is None


def test_agreement_never_asks_the_blue_only_keypoint_reader():
    class Keypoints:
        name = "keypoints"

        def read(self, crop):
            raise AssertionError("keypoints must not see non-blue dice")

    assert ReaderChain([Keypoints(), Ocr(4)]).read_agreed(_with_die(RED), (600, 360, 55)).value == 4


def _throw(color):
    return [_with_die(color, x=x) for x in range(300, 660, 60)] + [_with_die(color)] * 30


def _watch(frames, tray, chain):
    events, logger = [], Logger()
    desk = RollDesk(tray, logger, latest=lambda: None)
    run_watch(iter(frames), SettleDetector(settle_frames=3), chain, logger, events.append, tray=tray, desk=desk)
    return events, logger, desk


def test_other_dice_wait_for_a_person_and_post_once(tray):
    events, logger, desk = _watch(_throw(RED), tray, ReaderChain([Ocr(17)]))
    assert [e["type"] for e in events] == ["unconfirmed"]
    posted = desk.handle({"type": "accept_roll", "roll_id": "r1"})
    assert posted["type"] == "result" and posted["value"] == 17
    assert logger.confirmed == [("r1", 17)]
    assert desk.handle({"type": "accept_roll", "roll_id": "r1"}) is None


def test_waiting_roll_survives_picking_the_die_up(tray):
    lift = [_tray()] * 10
    events, _, desk = _watch(_throw(RED) + lift, tray, ReaderChain([Ocr(17)]))
    assert desk.handle({"type": "accept_roll", "roll_id": "r1"})["value"] == 17


def test_rejected_roll_never_posts(tray):
    _, logger, desk = _watch(_throw(RED), tray, ReaderChain([Ocr(17)]))
    assert desk.handle({"type": "reject_roll", "roll_id": "r1"})["type"] == "rejected"
    assert logger.rejected == ["r1"]
    assert desk.handle({"type": "accept_roll", "roll_id": "r1"}) is None


def test_new_throw_replaces_the_waiting_roll(tray):
    frames = _throw(RED) + [_tray()] * 10 + _throw(RED)
    _, _, desk = _watch(frames, tray, ReaderChain([Ocr(17)]))
    assert desk.handle({"type": "accept_roll", "roll_id": "r1"}) is None
    assert desk.handle({"type": "accept_roll", "roll_id": "r2"}) is not None


def test_disagreeing_crops_are_unread(tray):
    events, _, _ = _watch(_throw(RED), tray, ReaderChain([Ocr(17, 7)]))
    assert [e["type"] for e in events] == ["unread"]


def test_blue_dice_still_post_directly(tray):
    events, _, _ = _watch(_throw(BLUE), tray, ReaderChain([Ocr(12)]))
    assert [e["type"] for e in events] == ["result"]


def test_without_a_photo_other_dice_stay_ignored(tmp_path):
    events, logger, _ = _watch(_throw(RED), TrayReference(tmp_path / "none.npz"), ReaderChain([Ocr(17)]))
    assert events == [] and logger.n == 0


def test_capture_request(tmp_path):
    t = TrayReference(tmp_path / "t.npz")
    frame = {"f": None}
    desk = RollDesk(t, Logger(), latest=lambda: frame["f"])
    assert desk.handle({"type": "tray_capture"})["type"] == "tray_error"
    frame["f"] = _with_die(BLUE)
    assert "die" in desk.handle({"type": "tray_capture"})["reason"]
    frame["f"] = _tray()
    assert desk.handle({"type": "tray_capture"}) == {"type": "tray", "ready": True, "stale": False}
