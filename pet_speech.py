"""Layout, animation, and artwork for the desktop pet's speech bubbles."""

from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFilter, ImageOps


_READ_TIME = 6.0
_FADE_TIME = 1.35
_BURST_FADE_TIME = 0.16
_ENTER_TIME = 0.18
_MAX_BUBBLES = 3
_FADE_RISE = 25
BUBBLE_GAP = 9


@dataclass(eq=False)
class SpeechLine:
    text: str
    entered_at: float
    fades_at: float
    fade_duration: float = _FADE_TIME

    def fade_progress(self, now):
        return max(0.0, (now - self.fades_at) / self.fade_duration)

    def make_room(self, now):
        progress = self.fade_progress(now)
        if self.fade_duration * (1 - progress) > _BURST_FADE_TIME:
            # Shorten the remaining fade from its current opacity and position.
            self.fade_duration = _BURST_FADE_TIME / (1 - progress)
            self.fades_at = now - progress * self.fade_duration


class SpeechStack:
    def __init__(self):
        self.lines: list[SpeechLine] = []
        self.pending: list[str] = []

    def add(self, messages, now):
        self.pending = (self.pending + list(messages))[-_MAX_BUBBLES:]
        self._update(now)

    def clear(self):
        self.lines.clear()
        self.pending.clear()

    def _update(self, now):
        self.lines = [line for line in self.lines if line.fade_progress(now) < 1]
        capacity = _MAX_BUBBLES - len(self.lines)
        for message in self.pending[:capacity]:
            if self.lines:
                previous = self.lines[-1]
                previous.fades_at = min(previous.fades_at, now)
            self.lines.append(SpeechLine(message, now, now + _READ_TIME))
        del self.pending[:capacity]
        for oldest in self.lines[:len(self.pending)]:
            oldest.make_room(now)

    def frames(self, now):
        self._update(now)
        frames = []
        for line in self.lines:
            fade = line.fade_progress(now)
            entry = min(1.0, (now - line.entered_at) / _ENTER_TIME)
            opacity = (0.55 + 0.45 * entry) * (1 - fade ** 1.5)
            rise = _FADE_RISE * fade - 9 * (1 - entry) ** 2
            frames.append((line, opacity, round(rise)))
        return frames


def speech_position(pet, work_area, size):
    left, top, right, _ = pet
    work_left, work_top, work_right, work_bottom = work_area
    width, height = size
    gap = 8
    on_left = right + gap + width > work_right and left - work_left > work_right - right
    x = left - gap - width if on_left else right + gap
    y = top + 48
    return (
        max(work_left, min(x, work_right - width)),
        max(work_top, min(y, work_bottom - height)),
        on_left,
    )


def stack_positions(pet, work_area, sizes):
    """Align bubbles on the same side of the pet, with the newest at the bottom."""
    widest = max(width for width, _ in sizes)
    latest_height = sizes[-1][1]
    x, y, on_left = speech_position(pet, work_area, (widest, latest_height))
    history_height = sum(height + BUBBLE_GAP for _, height in sizes[:-1])
    headroom = _FADE_RISE if history_height else 0
    y = max(y, min(work_area[1] + history_height + headroom, work_area[3] - latest_height))
    y -= history_height
    positions = []
    for width, height in sizes:
        positions.append((x + (widest - width if on_left else 0), y))
        y += height + BUBBLE_GAP
    return positions, on_left


def bubble_surface(size, on_left):
    """Draw an original, softly shaded speech balloon at three times display size."""
    width, height = size
    left, top, right, bottom = 19, 5, width - 5, height - 6
    start = (left + 29, top)
    # Each row is the two handles and endpoint of one cubic Bézier segment.
    curves = [
        ((left + 64, top - 1), (right - 55, top - 2), (right - 26, top + 1)),
        ((right - 7, top + 2), (right, top + 11), (right, top + 21)),
        ((right + 1, bottom - 8), (right - 9, bottom), (right - 28, bottom)),
        ((right - 62, bottom + 1), (left + 49, bottom + 1), (left + 28, bottom)),
        ((left + 15, bottom), (left + 5, bottom - 3), (left + 2, bottom - 12)),
        ((left - 4, bottom - 6), (6, bottom - 4), (2, bottom - 9)),
        ((12, bottom - 11), (16, bottom - 15), (left, bottom - 21)),
        ((left - 3, top + 10), (left + 8, top), start),
    ]
    scale = 3
    points = [tuple(coord * scale for coord in start)]
    for handle_1, handle_2, end in curves:
        for step in range(1, 17):
            t = step / 16
            u = 1 - t
            points.append(tuple(round(scale * (u**3 * a + 3 * u*u*t*b
                                                 + 3 * u*t*t*c + t**3 * d))
                                for a, b, c, d in zip(start, handle_1, handle_2, end)))
        start = end

    resolution = (width * scale, height * scale)
    surface = Image.new("RGBA", resolution)
    shadow = [(x + scale, y + 3 * scale) for x, y in points]
    draw = ImageDraw.Draw(surface)
    draw.polygon(shadow, fill="#c5dbf5")
    draw.polygon(points, fill="#9abbe6")

    mask = Image.new("L", resolution)
    ImageDraw.Draw(mask).polygon(points, fill=255)
    gradient = Image.linear_gradient("L").resize(resolution)
    fill = ImageOps.colorize(gradient, "#f5fbff", "#d4eaff").convert("RGBA")
    fill.putalpha(mask.filter(ImageFilter.MinFilter(2 * scale + 1)))
    surface.alpha_composite(fill)

    draw = ImageDraw.Draw(surface)
    draw.line([(scale * x, scale * y) for x, y in
               ((left + 16, top + 10), (left + 23, top + 7), (left + 34, top + 6),
                (left + 55, top + 6))], fill="#ffffff", width=2 * scale, joint="curve")
    draw.ellipse(((right - 25) * scale, (top + 5) * scale,
                  (right - 18) * scale, (top + 8) * scale), fill="#ffffff")
    draw.ellipse(((right - 15) * scale, (top + 8) * scale,
                  (right - 12) * scale, (top + 10) * scale), fill="#ffffff")

    if on_left:
        surface = ImageOps.mirror(surface)
    surface = surface.resize(size, Image.Resampling.LANCZOS)
    # The transparent Tk window uses a color key, so only the outer cutout is binary.
    surface.putalpha(surface.getchannel("A").point(lambda alpha: 255 if alpha >= 120 else 0))
    return surface
