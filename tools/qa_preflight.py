"""Local visual cues learned from this session's RGB565 observations."""
from dataclasses import dataclass

import numpy as np


def pixels(frame):
    packed = np.frombuffer(frame.pixels, dtype=">u2").reshape(frame.height, frame.width)
    return np.stack((packed >> 11 << 3, (packed >> 5 & 63) << 2, (packed & 31) << 3), axis=2).astype(np.int16)


def difference(a, b):
    """Fraction of pixels with a visible change, independent of the color theme."""
    if a.shape != b.shape:
        return 1.0
    return float((np.abs(a - b).max(axis=2) > 32).mean())


def groups(mask, gap=1):
    indices = np.flatnonzero(mask)
    if indices.size:
        for group in np.split(indices, np.flatnonzero(np.diff(indices) > gap) + 1):
            yield int(group[0]), int(group[-1] + 1)


@dataclass(frozen=True)
class Tabs:
    top: int
    bottom: int
    count: int
    selected: int

    def point(self, index, height):
        return round(1000 * (index + 0.5) / self.count), round(500 * (self.top + self.bottom) / height)

    def body(self, image):
        return image[:self.top] if self.top > len(image) / 2 else image[self.bottom:]

    def matches(self, other):
        return other is not None and self.count == other.count and self.top < other.bottom and other.top < self.bottom


def tab_strip(image):
    """Find evenly spaced icons with one visually distinct selected cell at a screen edge."""
    height, width = image.shape[:2]
    border = image[:, [0, -1]].mean(axis=1, keepdims=True)
    ink = np.abs(image - border).max(axis=2) > 16
    rows = ink.mean(axis=1)
    bands = list(groups((rows > 0.02) & (rows < 0.9), max(2, height // 50)))
    for top, bottom in reversed(bands):
        if not (top >= 0.75 * height or bottom <= 0.25 * height):
            continue
        if not 0.035 * height <= bottom - top <= 0.16 * height:
            continue
        strip = ink[top:bottom]
        spans = list(groups(strip.any(axis=0), max(2, width // 45)))
        count = len(spans)
        if not 3 <= count <= 6:
            continue
        pitch = width / count
        if any(abs((left + right) / 2 - (i + 0.5) * pitch) > pitch / 5 for i, (left, right) in enumerate(spans)):
            continue
        sizes = [int(cell.sum()) for cell in np.array_split(strip, count, axis=1)]
        if min(sizes) and max(sizes) > 1.4 * sorted(sizes)[-2]:
            return Tabs(top, bottom, count, int(np.argmax(sizes)))
    return None


class Inconclusive(Exception):
    """A requested effect could not be verified on this run."""


def visit_tabs(session, feature):
    """Learn one transition, check the remaining destinations, then verify return."""
    start = tab_strip(session.image)
    if start is None:
        raise Inconclusive("no_navigation")
    original = start.body(session.image)
    visited = {start.selected}
    tested = False
    current = start
    for index in [i for i in range(start.count) if i != start.selected] + [start.selected]:
        before = start.body(session.image)
        session.send(current.point(index, len(session.image)))
        for attempt in range(3):
            observed = tab_strip(session.image)
            if start.matches(observed) and observed.selected == index:
                body = start.body(session.image)
                if difference(before, body) > 0.015:
                    break
            if attempt < 2:
                session.observe()
        else:
            raise Inconclusive("destination_unverified")
        visited.add(index)
        session.record("destination", selected=index, count=start.count)
        current = observed
        if not tested:
            tested = feature(session, current)
    if difference(original, start.body(session.image)) > 0.05:
        raise Inconclusive("return_unverified")
    return dict(destinations=len(visited), returned=True, feature=tested)


def disclosure(image):
    """Recognize a single trailing chevron with separate text in a menu row."""
    h, w = image.shape[:2]
    x = int(w * 0.8)
    ink = np.abs(image - image[:, :1]).max(axis=2) > 55
    candidates = []
    for a, b in groups(ink[:, x:].any(axis=1), 2):
        if a < h / 8 or b > h * 0.9 or not 3 <= b - a <= w / 16:
            continue
        parts = list(groups(ink[a:b, x:].any(axis=0)))
        if len(parts) < 2:
            continue
        left, right = parts[-1]
        if left - parts[-2][1] < right - left or not 2 <= right - left <= (b - a):
            continue
        glyph = ink[a:b, x+left:x+right]
        tip = np.flatnonzero(glyph[:, -1])
        if not tip.size or tip.min() == 0 or tip.max() == len(glyph) - 1:
            continue
        if glyph.mean() > 0.8 or not ink[a:b, w//6:3*w//4].any():
            continue
        candidates.append((round(1000 * (x + (left+right)/2) / w), round(500 * (a+b) / h)))
    return candidates[0] if len(candidates) == 1 else None



def back_arrow(image):
    """Locate a leading back arrow separated from a title, not an option in the page."""
    h, w = image.shape[:2]
    region = image[:h//5]
    ink = np.abs(region - region[:, :1]).max(axis=2) > 60
    for a, b in groups(ink[:, :w//6].any(axis=1)):
        if not 3 <= b - a <= w // 9 or a < h / 24:
            continue
        spans = list(groups(ink[a:b].any(axis=0), 2))
        if len(spans) < 2:
            continue
        left, right = spans[0]
        width = right - left
        if not (0 < left < right < w / 6 and 3 <= width <= w / 9 and spans[1][0] - right > width / 2):
            continue
        glyph = ink[a:b, left:right]
        line = int(glyph.sum(axis=1).argmax())
        if 0 < line < len(glyph) - 1 and glyph[line].sum() >= width * 0.7:
            return round(500 * (left + right) / w), round(500 * (a + b) / h)
    return None


@dataclass
class Cue:
    """A visual trigger and its observed feedback, private to one run."""
    source: np.ndarray
    outcome: np.ndarray
    action: dict

    def matches(self, image):
        if self.source.shape != image.shape or self.action.get("end") is not None:
            return False
        # Compare the candidate control and the surrounding scene separately.
        h, w = image.shape[:2]
        x = round(self.action["x"] * (w - 1) / 1000)
        y = round(self.action["y"] * (h - 1) / 1000)
        r = max(2, min(h, w) // 12)
        area = np.s_[max(y-r, 0):y+r+1, max(x-r, 0):x+r+1]
        patch = self.source[area]
        return (np.ptp(patch, axis=(0, 1)).max() > 48 and difference(patch, image[area]) < .05
                and difference(self.source, image) < .12 and difference(self.outcome, image) > .12)


def text_center(image, x, y):
    """Refine a coarse point only near a single line of high contrast lettering."""
    h, w = image.shape[:2]
    cx, cy = round(x * (w-1) / 1000), round(y * (h-1) / 1000)
    radius = max(4, min(h, w) // 8)
    top, left = max(0, cy-radius), max(0, cx-2*radius)
    patch = image[top:cy+radius+1, left:cx+2*radius+1].mean(axis=2)
    if np.ptp(patch) < 90:
        return None
    candidates = []
    # Use both polarities for light and dark themes.
    for brightness in (patch, 255 - patch):
        mask = brightness > 200
        strokes = (mask[:, 1:] != mask[:, :-1]).sum(axis=1)
        for a, b in groups(strokes >= 5, 2):
            if not 2 <= b-a <= radius:
                continue
            for l, r in groups(mask[a:b].any(axis=0), max(2, (b-a)//2)):
                word = mask[a:b, l:r]
                if r-l < 2*(b-a) or not .1 < word.mean() < .8:
                    continue
                if (word[:, 1:] != word[:, :-1]).sum(axis=1).max() < 5:
                    continue
                dx, dy = left + (l+r)/2 - cx, top + (a+b)/2 - cy
                if abs(dx) <= 2 * radius and abs(dy) <= radius:
                    candidates.append((dx**2+dy**2, round(1000*(cx+dx)/w), round(1000*(cy+dy)/h)))
    if candidates:
        return min(candidates)[1:]
    return None


def nearby_target(image, hint):
    """Look in every direction for a circular marker with concentric contrasting edges."""
    h, w = image.shape[:2]
    scale = min(h, w)
    cx, cy = round(hint[0] * w / 1000), round(hint[1] * h / 1000)
    reach = scale // 3
    radius = min(16, scale // 10)
    if radius < 5:
        return None
    region = image.astype(np.float32)
    ys = np.arange(max(cy-reach, radius), min(cy+reach, h-radius))
    xs = np.arange(max(cx-reach, radius), min(cx+reach, w-radius))
    if not xs.size or not ys.size:
        return None
    y, x = ys[:, None], xs[None, :]
    angles = np.arange(16) * np.pi / 8
    light = np.zeros((len(ys), len(xs), 3), dtype=np.float32)
    dark = np.zeros_like(light)
    previous = region[y, x]
    inner = previous
    for r in range(1, radius + 1):
        offsets = zip(np.rint(r*np.sin(angles)).astype(int), np.rint(r*np.cos(angles)).astype(int))
        samples = np.stack([region[y+dy, x+dx] for dy, dx in offsets])
        # Compare across two pixels so a rasterized edge can straddle adjacent radii.
        # Unchanged rays count against agreement, otherwise straight lines look circular.
        if r > 2:
            gradient = samples - inner
            agreement = np.abs(np.sign(gradient).mean(axis=0))
            edge = np.clip(gradient, -96, 96).mean(axis=0) * agreement
            light = np.maximum(light, edge)
            dark = np.maximum(dark, -edge)
        inner, previous = previous, samples
    # Chromatic rings can disappear entirely in a grayscale conversion.
    score = np.minimum(light, dark).max(axis=2)
    score = np.where((y-cy)**2 + (x-cx)**2 <= reach**2, score, 0)
    iy, ix = np.unravel_index(score.argmax(), score.shape)
    # With many candidate centers, random texture can produce competing local peaks.
    contenders = score[(y - ys[iy])**2 + (x - xs[ix])**2 > radius**2]
    if score[iy, ix] < 48 or score[iy, ix] < 1.25 * contenders.max(initial=0):
        return None
    return round(1000 * int(xs[ix]) / w), round(1000 * int(ys[iy]) / h)


def _palette(image):
    red, green, blue = (image >> 5).transpose(2, 0, 1)
    return (red << 6) + (green << 3) + blue


def _area_sum(field, radius):
    table = np.pad(field, radius).cumsum(0).cumsum(1)
    k = radius * 2
    return table[k:, k:] + table[:-k, :-k] - table[:-k, k:] - table[k:, :-k]


class MovingTarget:
    """Back-project colors specific to an acquired target. Discard the model at the end of a run."""

    def __init__(self, image, point):
        self.shape = image.shape
        h, w = image.shape[:2]
        x, y = round(point[0] * (w-1) / 1000), round(point[1] * (h-1) / 1000)
        self.radius = r = max(3, min(h, w) // 14)
        colors = _palette(image)
        crop = colors[max(0,y-r):y+r, max(0,x-r):x+r]
        counts = np.bincount(crop.ravel(), minlength=512)
        totals = np.bincount(colors.ravel(), minlength=512)
        self.weights = np.where(counts >= 4, counts / (totals + 1), 0)
        self.initial = self.weights[crop].sum()
        self.absent = False

    def find(self, image):
        if self.shape != image.shape or self.initial < self.radius:
            return None
        colors = _palette(image)
        scores = _area_sum(self.weights[colors], self.radius)
        if scores.max() < self.initial * .08:
            self.absent = True
            return None
        if not self.absent:
            return None
        # Require a single compact match after the object has actually left the scene.
        y, x = np.unravel_index(scores.argmax(), scores.shape)
        r = 2 * self.radius
        best = scores[y, x]
        scores[max(0,y-r):y+r, max(0,x-r):x+r] = 0
        if best < max(self.radius, self.initial * .25, 1.6 * scores.max()):
            return None
        h, w = self.shape[:2]
        return round(int(x)*1000/w), round(int(y)*1000/h)
