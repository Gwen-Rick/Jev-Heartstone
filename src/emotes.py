"""Match-scoped emote scheduling. No desktop dependencies at import time."""

EMOTES = {
    'thanks': ('感谢', (810, 680)),
    'well_played': ('称赞', (770, 770)),
    'greetings': ('问候', (770, 860)),
    'wow': ('惊叹', (1110, 680)),
    'oops': ('失误', (1160, 770)),
    'threaten': ('威胁', (1160, 860)),
}
BUBBLE_ROI = (590, 235, 875, 430)
DEFAULT_SETTINGS = dict(opening_enabled=False, opening_kind='greetings',
                        reply_enabled=False, reply_kind='greetings')


def normalize_settings(raw, strict=False):
    if not isinstance(raw, dict):
        if strict:
            raise ValueError('表情设置必须是对象')
        raw = {}
    result = dict(DEFAULT_SETTINGS)
    for key, default in result.items():
        value = raw.get(key, default)
        valid = (type(value) is bool if key.endswith('enabled')
                 else isinstance(value, str) and value in EMOTES)
        if not valid and strict:
            raise ValueError(f'无效的表情设置：{key}')
        result[key] = value if valid else default
    return result


def perform_emote(kind, *, right, left, wait, stopped):
    """Complete one gesture, checking cancellation between input boundaries."""
    point = EMOTES[kind][1]  # Reject invalid choice before any input.
    if stopped():
        return False
    right(960, 850)
    wait(0.5)
    if stopped():
        return False
    left(*point)
    return True


class EmoteSession:
    OPENING_DELAY_SECONDS = 7.0
    POLL_SECONDS = 0.75
    COOLDOWN_SECONDS = 5.0
    REPLY_TTL = 3.0

    def __init__(self):
        self.reset(saw_mulligan=False)

    def reset(self, *, saw_mulligan):
        self.opening_pending = bool(saw_mulligan)
        self.opening_since = None
        self.next_poll = 0.0
        self.last_sent = float('-inf')
        self.hits = self.blanks = 0
        self.latched = False
        self.reply_until = None

    def step(self, *, now, turn, ready, safe, settings, read_bubble, send):
        """Return True when an emote (or opening readiness wait) owns this tick.

        read_bubble: None = unknown/unavailable, '' = observed absent,
        non-empty = visible bubble with text. Unknown frames never rearm.
        """
        if turn <= 0:
            return False
        if not settings['opening_enabled']:
            self.opening_pending = False
        if self.opening_pending:
            if self.opening_since is None:
                self.opening_since = now
            if turn > 1 or now - self.opening_since >= 12:
                self.opening_pending = False
            elif safe:
                # Power.log can enter turn one before the opening animation ends.
                if now - self.opening_since < self.OPENING_DELAY_SECONDS or not ready:
                    return True
                # Consume before dispatch: an uncertain click must not be repeated.
                self.opening_pending = False
                send(settings['opening_kind'])
                self.last_sent = now
                return True
        if not settings['reply_enabled']:
            self.reply_until = None
            return False
        if now >= self.next_poll:
            self.next_poll = now + self.POLL_SECONDS
            text = read_bubble()
            if text is not None:
                if text:
                    self.blanks = 0
                    self.hits += 1
                    if self.hits >= 2 and not self.latched:
                        self.latched = True
                        self.reply_until = now + self.REPLY_TTL
                else:
                    self.hits = 0
                    self.blanks += 1
                    if self.blanks >= 2:
                        self.latched = False
                        self.reply_until = None
        if self.reply_until is not None:
            if now > self.reply_until:
                self.reply_until = None
            elif safe and ready and now - self.last_sent >= self.COOLDOWN_SECONDS:
                self.reply_until = None
                send(settings['reply_kind'])
                self.last_sent = now
                return True
        return False


def bubble_crop(image):
    """Find a large cream speech bubble in a BGR ROI; no OCR on bare boards.

    Returns the bubble interior or None. Size tests are relative to the ROI
    so the same calibrated box works with client scaling.
    """
    import cv2
    import numpy as np
    if image is None or image.size == 0:
        return None
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array([0, 0, 185]), np.array([179, 65, 255]))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    height, width = image.shape[:2]
    for contour in sorted(contours, key=cv2.contourArea, reverse=True):
        x, y, w, h = cv2.boundingRect(contour)
        if not (w >= width * .45 and h >= height * .35 and
                .9 < w / max(h, 1) < 4 and
                cv2.contourArea(contour) >= width * height * .22):
            continue
        if cv2.contourArea(contour) / (w * h) < .65:
            continue
        # Keep text, trim the outline and tail.
        pad_x, pad_y = max(3, w // 20), max(3, h // 12)
        return image[y+pad_y:y+h-pad_y, x+pad_x:x+w-pad_x]
    return None
