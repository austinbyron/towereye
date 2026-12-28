# Any-colour dice: design

## Revision 2026-12-27 (what 0.4.3 actually is; overrides sections 1, 1b and Staging below)

Approved by Austin with a request for a fresh review. Two independent reviews
plus tests on recorded frames changed the first release.

**Why the draft was unsafe**
- OCR without the blue-only steps answered 26 of 33 confirmed rolls and got 4
  wrong at confidence 1.0. The draft would have posted those.
- Replacing the blue mask would have stopped every existing user's rolls after
  the auto-update, since none of them has an empty-tray photo.
- A photo goes stale when the light changes (4 of 18 dice found 75 min later,
  with a naive finder). Blending dieless settles into it can absorb a missed die.

**What was built**
- The blue path is unchanged and always goes first. `towereye/tray.py` is a
  fallback, used only when blue finds nothing and an empty-tray photo exists.
- Finder: per-channel gain correction, Lab chroma / lightness difference, then
  the most compact die-sized region (not the largest). Too much other change =
  a hand or a stale photo: no read. Three such settles in a row ask for a retake.
- Reading: OCR on plain crops, all three crop scales must agree. No keypoints,
  no recentring, no template saving (all three assume a blue body).
- Results are `unconfirmed` events, which the published extension ignores. The
  app shows "Post N" / "Wrong, don't post"; accepting emits a normal `result`.
  Answers are logged as evidence for dropping the confirmation later.
- The photo is taken only by button, on the Dice and Play steps (the Camera
  step has no live feed). No auto-refresh, no CLI bootstrap, no crop masking.

**Evidence** (33 confirmed blue rolls, photo faked from a session median)

| Colour | Found | Right | Wrong | Unread |
|---|---|---|---|---|
| Blue, forced through the fallback | 33 | 15 | 0 | 18 |
| Recoloured red | 33 | 14 | 0 | 19 |
| Recoloured green | 33 | 11 | 0 | 22 |

These are the same 33 rolls three times, not 99 independent ones.

**Release gate:** real red and pink dice with a real empty-tray photo, 0 wrong.
**Known limits:** low answer rate until section 2; a blue-lit tower can still
satisfy the blue mask and block the fallback; low-contrast dice are not found.

---

# Original draft (2026-09-19)

Status: drafted 2026-09-19 after Austin pointed out that users may not own blue
dice. No code written. Review this, then write the implementation plan.

## Problem

The reader assumes a blue die with white numerals in three places:

| Place | Assumption | Non-blue die |
|---|---|---|
| `presence.py` `die_present` | HSV band H 95-135, S >= 130 | every settle rejected; no roll ever posts, nothing explains why |
| `topface.py` `die_blob` | same blue mask locates and sizes the die | no crop, so the Apple Vision fallback never runs either |
| `topface.py` `lettering` | body is blue-shifted (B-R high), paint is colour-neutral and bright | red: B-R negative, everything "neutral", garbage mask. Black/white/grey: no colour axis. Dark ink on a light body: wrong polarity |

README, site and app copy never say "blue". towereye is public (GitHub release,
Chrome Web Store, towereye.austinbyron.com), so a stranger with a red d20 gets
a silent total failure. The app even promises "uncalibrated dice still work
through Apple's text recognition", which is false for any non-blue die.

## Goals

1. Any opaque die that contrasts with the tray is found and cropped, so at
   minimum it reads through Apple Vision.
2. Keypoint (template) reading works for any coloured body with light neutral
   numerals: red, pink, green, purple, and blue exactly as today.
3. Zero regression on the labeled blue set (87 frames, 77 answered, 0 wrong at
   last count; the rule stays "0 wrong").

Non-goals for the first pass: translucent/glitter dice, multi-colour swirls with
no dominant body colour, metallic ink, several dice in the tray at once.

## Design

### 1. Colour-free die finder (replaces the HSV mask in presence + die_blob)

One function, `find_die(frame, reference) -> (cx, cy, radius) | None`, used by
both the presence gate and the top-face crop (today they duplicate the mask).

- Reference = a frame of the EMPTY tray. Foreground = pixels that differ from
  it. Compare in Lab with lightness down-weighted, so a hand shadow (darker,
  same chroma) scores low while a die (different chroma, or a big lightness
  jump) scores high. This takes over the job the S >= 130 floor does today.
- Largest foreground component, then the existing guards plus shape:
  radius >= MIN_DIE_RADIUS, a max radius, and compactness (area vs bounding
  circle) so hands and arms are rejected. `_at_frame_edge` reroll policy stays.
- Reference lifecycle: captured explicitly in the app's Camera step ("take the
  dice out of the tray" then a button: fits the guided journey), stored in the
  data dir; refreshed automatically on every settle where no die is found
  (slow blend, so lighting drift is followed). CLI watch without a stored
  reference bootstraps from the first dieless settle and says so in the log.
- Position-only dedup and the settle detector are colour-free already and do
  not change.

Risk: a black die on the dark tray has little contrast in any space. Accept for
now; the dark-frame chip (roadmap) should grow a "can't see a die" sibling.

### 1b. Any tray, not just a black one (added 2026-09-19, Austin)

Austin's tray is solid black; users' trays may be light, coloured, wood, felt
or printed. The reference-frame finder is tray-agnostic by construction (it
asks "what differs from the empty tray", never "what colour is the tray"), and
a static camera makes even a patterned tray subtract cleanly. But the current
code leans on the black tray in three quieter ways, all to be fixed in (1):

- **Tray pixels inside the crop.** The square top-face crop reaches past the
  die's outline at the corners (half-size 0.75r to 0.85r, corner at 1.06r to
  1.2r). On a black tray those corners are dark and the brightness threshold
  drops them for free. On a white or pale tray they are bright AND neutral,
  i.e. indistinguishable from paint. Fix: `find_die` also returns the
  foreground mask, and the crop is masked to the die before `lettering` and
  before the body-colour estimate.
- **Shadows.** On black, a cast shadow is nearly invisible. On a light tray the
  die's own shadow is a large lightness change attached to the die: it would
  merge into the blob and drag the centroid off the top face (off-centre crops
  are already the top error source). The foreground test must treat "darker,
  same chroma" as shadow, not die: compare chroma and the lightness RATIO, not
  a plain absolute difference. Hand shadows get rejected by the same rule.
- **Brightness heuristics.** The dark-frame idea (frame mean ~19 bad vs ~112
  good) is calibrated on a black tray, where the mean is low by nature. A white
  tray reads bright in a dim room. Measure darkness on the die region or
  relative to the stored reference, not the whole-frame mean.

Contrast is the real requirement, in both directions: black die on black tray
and white die on white tray are the same failure. The "can't see a die" chip
covers both.

Test data without buying trays: line Austin's tray with white paper, a coloured
cloth or felt, and something patterned (a printed page), capture an empty
reference plus a few rolls on each. Blue dice on these liners isolate the tray
variable; red/pink on black isolate the die variable.

### 2. Lettering mask generalised from "blue" to "the body's own colour"

Keep the algorithm, swap the axis. Today: `blue_shift = B - R`, paint is where
the shift is small, cutoff = min(Otsu, 0.5 * median), then brightness,
component-size filter, dilate. General form:

- Estimate the body colour per crop (median chroma of the central disc; the
  body is the majority of the crop).
- `body_shift` = projection of each pixel's chroma onto the body's chroma
  direction. Paint (neutral) projects near 0, body projects high, tinted glare
  lands between, exactly the structure the Otsu / 0.5-median cutoff exploits.
- For a blue body the axis is approximately B-R, so the existing eval must
  reproduce. That is the regression test.
- Low-chroma bodies (pink is the near case; grey/black/white the extreme):
  when the body's chroma magnitude is under a floor the projection is
  meaningless, so fall back to a brightness-only split. Pink with white
  numerals is the stress test for where that floor sits.

### 3. Deferred: inverted polarity and non-neutral ink

Dark numerals on a light body, gold/silver ink. Brightness split in either
polarity ("ink = the minority brightness mode inside the die"). Not needed for
Austin's dice (blue, red, pink: all white numerals). Ship as best-effort later;
those dice still get found by (1) and read by Vision meanwhile.

### 4. Templates and calibration

Templates are lettering masks, so they are colour-independent in principle:
a red d20 from the same mould could match blue-die templates. Do not rely on
it (fonts differ between dice, as the "third die" incident showed). Pools stay
per die type; the calibrate screen needs no UI change beyond working at all
for non-blue dice, which (1) and (2) give it.

## Data and evaluation

- Real frames: Austin captures red and pink dice (white numerals), ~10 rolls
  each plus ONE EMPTY-TRAY frame per session:
  `.venv/bin/python -m towereye capture --camera 1 --zoom 1.0 --out-dir captures/colors`
  (quit the app's watch first; s = save, q = quit). Label by eye.
- Synthetic: hue-rotate the labeled blue frames (body hue moves, white paint
  stays neutral) to get green/purple/orange coverage for (1) and (2). Cannot
  fake neutral bodies or dark ink, so (3) stays unvalidated until real dice.
- Gates: blue set unchanged (0 wrong, answered count within 1-2 of today);
  junk set (hands, shadows, empty tray) still rejected by the new finder; new
  colour sets 0 wrong, answer rate reported per colour.
- Keep the habit: always eyeball a "wrong" before trusting the label.

## Staging

| Release | Contents |
|---|---|
| 0.4.3 | (1) colour-free finder + empty-tray step in the app. Turns silent failure into Vision reads for every die. Also the first real auto-update (0.4.2 -> 0.4.3) and the first live click of the Restart chip. |
| 0.4.4 | (2) generalised lettering, validated on blue + red + pink + hue-rotated sets. |
| later | (3) polarity / metallic ink; "can't see a die" chip alongside the dark-frame chip. |

Stopgap available any time before 0.4.3: one honest line on the site and README
("tuned for solid-colour dice; today it reads blue dice with white numerals
best"). Outward-facing, so Austin's call.

## Open questions for review

1. Empty-tray capture as an explicit app step (recommended) vs fully automatic
   background learning (no UI, but fragile when a die sits in the tray at start).
2. Is the stopgap copy worth shipping tonight/tomorrow, or wait for 0.4.3?
3. Bundle the dark-frame chip into 0.4.3 or keep releases single-purpose?
