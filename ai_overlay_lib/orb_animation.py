"""Orb animation system: the painted black hole, its idle/thinking timing, hover, opening and drag behaviour.

All motion of the collapsed orb lives here so the overlay window only wires signals to it.
Motion is time-based (delta time), so it stays smooth and the same speed at any frame rate.
"""
import time
from .core import *

ORB_FRAME_MS = 16          # ~60 fps while the orb is visible (the timer stops when it is hidden)
ORB_CLOCK_RATE = 1.25      # disk rotation speed (clock units per second)
ORB_THINK_RATE = 1.50      # extra speed while thinking
ORB_HOVER_RATE = 9.0       # easing rates (1/seconds): higher = snappier
ORB_THINK_RATE_EASE = 3.5
ORB_APPEAR_RATE = 7.0
ORB_OPEN_SECONDS = 0.80    # length of the opening burst


def should_hover_expand(visible, collapsed, closing, dragging, settings_open, enabled, over_orb):
    """Hover-to-open policy, kept next to the orb it belongs to (Settings must never trigger it)."""
    return bool(visible and collapsed and not closing and not dragging and not settings_open
                and enabled and over_orb)


def _rgba(color, alpha):
    """A copy of a colour with a clamped alpha (Qt wants 0..255 ints)."""
    c = QColor(color); c.setAlpha(max(0, min(255, int(alpha)))); return c


def _clamp01(x):
    return max(0.0, min(1.0, x))


def _smooth(x):
    """Smoothstep: gentle start and end."""
    x = _clamp01(x); return x * x * (3 - 2 * x)


def _ease_out(x):
    """Cubic ease-out: fast start, soft landing."""
    x = _clamp01(x); return 1 - (1 - x) ** 3


def _damp(cur, target, rate, dt):
    """Frame-rate independent exponential easing toward a target."""
    return cur + (target - cur) * (1 - math.exp(-rate * dt))


def px_room(c, R):
    """How far the aura may spread before it would be clipped by the (square) orb window."""
    return max(R * 1.5, min(c.x(), c.y()) - 2)


def paint_black_hole(p, c, R, accent, aura, clock, think=0.0, glow=1.0, waves=0.0, level=0.0, burst=0.0):
    """A black hole drawn with exactly two elements: a flat black disc and the aura around it.

    The disc is pure black, perfectly circular and flat 2D - no shading, no highlight, no outline, no rings.
    The aura is one smooth radial glow in its own colour that surrounds the disc, fading to nothing at its edge.
    The orb colour only tints the innermost light just outside the horizon (a soft hue, never a band), so the
    two colours stay independently configurable and neither can change the other.

    `think`, `glow`, `waves`/`level` and the opening `burst` change the aura's brightness and spread only: a
    slow breath at rest, a little more light while thinking/listening/speaking, a short flash when the orb
    appears. Nothing here adds a shape - there is never a ring, a disk, an arc or a second circle.
    """
    accent = QColor(accent) if QColor(accent).isValid() else QColor("#6c8cf5")
    aura = QColor(aura) if QColor(aura).isValid() else QColor(accent)
    think, burst = _clamp01(think), _clamp01(burst)
    waves, level = _clamp01(waves), _clamp01(level)
    flash = burst * burst
    breath = math.sin(clock * 0.85)                            # one slow, calm cycle
    swell = 1.0 + 0.030 * breath + 0.022 * flash               # the aura gently expands and contracts
    heat = (0.90 + 0.24 * think + 0.16 * (glow - 1.0) + 0.10 * waves * (0.4 + 0.6 * level)) \
        * (1.0 + 0.13 * breath + 0.50 * flash)                 # ... and brightens/dims as it breathes
    room = px_room(c, R)

    # --- the aura: one smooth radial glow, brightest at the horizon, fading to nothing ---
    ar = min(R * 2.05 * swell, room)
    g = QRadialGradient(c, ar)
    for t, a in ((0.00, 0.00), (0.30, 0.12), (0.455, 1.00), (0.57, 0.58),
                 (0.72, 0.26), (0.87, 0.085), (1.00, 0.00)):
        g.setColorAt(t, _rgba(aura, 94 * a * heat))
    p.setPen(Qt.PenStyle.NoPen); p.setBrush(g); p.drawEllipse(c, ar, ar)

    # --- the orb colour: a quiet tint on the inner light only; the wide atmosphere stays pure aura ---
    if (accent.rgb() & 0xFFFFFF) != (aura.rgb() & 0xFFFFFF):
        ig = QRadialGradient(c, R * 1.62)
        ig.setColorAt(0.00, _rgba(accent, 0))
        ig.setColorAt(0.60, _rgba(accent, 0))
        ig.setColorAt(0.79, _rgba(accent, 30 * heat))
        ig.setColorAt(1.00, _rgba(accent, 0))
        p.setBrush(ig); p.drawEllipse(c, R * 1.62, R * 1.62)

    # --- the black hole itself: one flat, pure black circle, and nothing else ---
    p.setPen(Qt.PenStyle.NoPen); p.setBrush(QColor(0, 0, 0)); p.drawEllipse(c, R, R)

class Orb(QWidget):
    """The small black hole in the chat's top row: a black disc with its aura, matching the collapsed orb."""
    def __init__(s):
        super().__init__(); s.setFixedSize(46, 46); s.mode = "idle"; s.level = 0.0; s.t = 0.0
        s.color = QColor("#6c8cf5"); s.aura = QColor("#6c8cf5"); s._last = None

    def set_color(s, color):
        c = color if isinstance(color, QColor) else QColor(str(color))
        if c.isValid(): s.color = c; s.update()

    def set_colors(s, color, aura=None):
        s.set_color(color)
        a = aura if isinstance(aura, QColor) else QColor(str(aura)) if aura else None
        if a is not None and a.isValid(): s.aura = a; s.update()

    def paintEvent(s, e):
        now = time.perf_counter()
        dt = 0.016 if s._last is None else min(0.05, now - s._last)
        s._last = now
        s.t += (ORB_CLOCK_RATE + (0.9 if s.mode == "thinking" else 0.0)) * dt
        p = QPainter(s); p.setRenderHint(QPainter.RenderHint.Antialiasing)
        think = 1.0 if s.mode == "thinking" else 0.0
        glow = 1.0 + (0.35 if s.mode == "listening" else 0.0) + (0.25 if s.mode == "speaking" else 0.0)
        paint_black_hole(p, QPointF(23, 23), 9.6, s.color, s.aura, s.t, think=think, glow=glow,
                         waves=1.0 if s.mode == "speaking" else 0.0, level=s.level)


class AIOrb(QWidget):
    """The collapsed overlay: a pure black circle inside a soft, glowing aura, docked where you like.

    Two elements only - the flat black disc and the aura around it. Hovering brightens the aura and opens the
    overlay; dragging docks it in a new place. When the AI thinks or speaks the aura brightens and swells a
    little. When it appears it fades and scales in with a brief flash of the aura (call `play_open()` to
    replay that at any time). The disc itself never moves, turns or changes.
    """
    clicked = pyqtSignal(); move_by = pyqtSignal(int, int); released = pyqtSignal()

    def __init__(s, size=96, color="#6c8cf5", aura=None):
        super().__init__()
        s.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        s.setFixedSize(size, size); s.setCursor(Qt.CursorShape.PointingHandCursor)
        s.setToolTip("AI Overlay - hover to open  ·  drag to move")
        s.mode = "idle"; s.level = 0.0; s.clock = 0.0; s.hover = False; s._drag = None; s._moved = False
        s.hv = 0.0; s.bob = 0.0; s.think = 0.0      # eased hover / idle float / eased thinking amount
        s.appear = 1.0                               # eased 0..1 fade/scale-in
        s.burst = 0.0                                # 1 -> 0 while the opening burst plays
        s._open_t = 1.0; s._last = None
        s.skip_open = False                          # set by the chat when it hands the orb back: no opening burst
        c = QColor(color); s.color = c if c.isValid() else QColor("#6c8cf5")
        a = QColor(aura) if aura and QColor(aura).isValid() else QColor(s.color)
        s.aura = a
        s.anim = QTimer(s); s.anim.setTimerType(Qt.TimerType.PreciseTimer)
        s.anim.timeout.connect(s._tick)              # runs only while the orb is actually on screen

    def play_open(self):
        """Replay the opening: a soft fade/scale-in with a brief flash of the aura."""
        self.appear = 0.0; self._open_t = 0.0; self.burst = 1.0

    def _tick(s):
        now = time.perf_counter()
        dt = 0.016 if s._last is None else min(0.05, now - s._last)   # clamp so a stall never makes a jump
        s._last = now
        s.hv = _damp(s.hv, 1.0 if s.hover else 0.0, ORB_HOVER_RATE, dt)
        s.think = _damp(s.think, 1.0 if s.mode == "thinking" else 0.0, ORB_THINK_RATE_EASE, dt)
        s.appear = _damp(s.appear, 1.0, ORB_APPEAR_RATE, dt)
        if s._open_t < 1.0:
            s._open_t = min(1.0, s._open_t + dt / ORB_OPEN_SECONDS)
            s.burst = 1.0 - _smooth(s._open_t)
        else:
            s.burst = 0.0
        # the aura breathes a touch faster during the opening, then settles back
        s.clock += (ORB_CLOCK_RATE + ORB_THINK_RATE * s.think + 2.0 * s.burst) * dt
        s.bob = 1.2 * math.sin(s.clock * 0.55)
        s.update()

    def set_color(s, color):
        c = color if isinstance(color, QColor) else QColor(str(color))
        if c.isValid(): s.color = c; s.update()

    def set_colors(s, color, aura=None):
        """The energy colour and the aura colour are independent; aura=None keeps the current aura."""
        s.set_color(color)
        if aura is not None:
            a = aura if isinstance(aura, QColor) else QColor(str(aura))
            if a.isValid(): s.aura = a; s.update()

    def showEvent(s, e):
        super().showEvent(e)
        s._last = None
        if s.skip_open:                              # the chat just folded into this orb: continue seamlessly
            s.skip_open = False; s.appear = 1.0; s.burst = 0.0; s._open_t = 1.0
        else:
            s.play_open()                            # every time the orb shows, it opens nicely
        if not s.anim.isActive(): s.anim.start(ORB_FRAME_MS)

    def hideEvent(s, e):
        s.anim.stop()                                # no timer work while the chat covers the orb
        super().hideEvent(e)

    def enterEvent(s, e): s.hover = True; s.update()
    def leaveEvent(s, e): s.hover = False; s.update()

    def mousePressEvent(s, e):
        if e.button() == Qt.MouseButton.LeftButton: s._drag = e.globalPosition().toPoint(); s._moved = False

    def mouseMoveEvent(s, e):
        if s._drag is None: return
        p = e.globalPosition().toPoint(); d = p - s._drag
        if not s._moved and d.manhattanLength() < 4: return
        s._moved = True; s.move_by.emit(d.x(), d.y()); s._drag = p

    def mouseReleaseEvent(s, e):
        if s._drag is None: return
        s._drag = None
        if s._moved: s.released.emit()
        else: s.clicked.emit()

    def paintEvent(s, e):
        p = QPainter(s); p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = s.width(); R = w * 0.23 * (1.0 + 0.035 * s.hv)       # hovering swells it very slightly
        c = QPointF(w / 2, w / 2 + s.bob)
        glow = 1.0 + 0.30 * s.hv + (0.25 if s.mode == "listening" else 0.0)
        waves = 1.0 if s.mode == "speaking" else 0.0
        ap = _smooth(s.appear)
        if ap < 0.999:                                           # fade + scale in from 82%
            k = 0.82 + 0.18 * ap
            p.setOpacity(ap)
            p.translate(c); p.scale(k, k); p.translate(-c.x(), -c.y())
        paint_black_hole(p, c, R, s.color, s.aura, s.clock, think=s.think, glow=glow,
                         waves=waves, level=s.level, burst=s.burst)

__all__ = [n for n in globals() if not n.startswith('__')]
