"""Chat animation: the orb -> chat unfold, the chat -> orb fold, and the spring that follows a growing reply.

The overlay owns the window; this module owns the motion. Keeping the curves, the frame maths and the painting
together makes the transitions testable without a live overlay, and keeps the orb's own animation independent.

How it works
------------
* The chat is ONE continuous surface. It is born from the orb's event horizon (a small circle at the orb's centre),
  grows out of the nearest corner and glides into its docked spot as a single motion. The orb itself is painted on
  top and dissolves into the surface, so the hand-off has no flash, no blank frame and no disc popping in.
* The window just follows the surface (surface + a margin for the halo). The surface keeps sub-pixel positions,
  so edges move smoothly instead of snapping from pixel to pixel.
* Collapsing is the same motion the other way round and ends with the orb fading in on top of the shrinking
  surface, so the real orb can take over without a visible swap.
* Height changes while a reply streams use a critically damped spring (`smooth_damp`) that keeps its velocity when
  the target moves, so a growing reply flows instead of restarting an animation every few tokens.
"""
import math
from dataclasses import dataclass

from .core import *
from .panel import PANEL_RADIUS
from .orb_animation import paint_black_hole
from PyQt6.QtWidgets import QGraphicsOpacityEffect

OPEN_MS = 560                 # orb -> chat
CLOSE_MS = 360                # chat -> orb (or away)
FADE_MS = 190                 # the real controls fade in over the finished surface
BLOOM_MS = 560                # light spilling out of the orb while the chat unfolds
SETTLE_TIME = 0.17            # spring "smooth time" (s) for height changes while a reply streams in
SETTLE_MS = 220               # kept for callers that pass a nominal duration
GROW_END = 0.78               # the surface finishes unfolding here ...
GLIDE_START = 0.20            # ... while the sideways glide already blends in (one flowing path, no stages)
PANEL_MARGIN = 16             # window margin around the panel (halo + shadow live here)
ORB_FADE_END = 0.34           # the orb has dissolved into the surface by this point of the unfold
ORB_SCALE_MIN = 0.72          # the orb contracts slightly as it hands over
HOVER_RATE = 11.0             # chat hover easing (1/seconds): quick but never snappy
HOVER_LIFT = 3.0              # px the panel rises inside its (fixed) window while hovered


def hover_ease(cur, target, dt, rate=HOVER_RATE):
    """Frame-rate independent easing for the chat's hover response (0..1)."""
    return cur + (target - cur) * (1.0 - math.exp(-rate * max(0.0, dt)))


def hover_margins(hv, base=PANEL_MARGIN, lift=HOVER_LIFT):
    """Layout margins that lift the panel by `lift` px while keeping the TOTAL constant.

    Keeping left+right and top+bottom unchanged means the window target computed by target() does not move,
    so the hover lift can never fight the unfold or the streaming spring.
    """
    up = int(round(lift * max(0.0, min(1.0, hv))))
    return (int(base), int(base) - up, int(base), int(base) + up)


def _c01(t): return max(0.0, min(1.0, t))


def ease_out_quint(t): t = _c01(t); return 1.0 - (1.0 - t) ** 5


def ease_out_quart(t): t = _c01(t); return 1.0 - (1.0 - t) ** 4


def ease_out_cubic(t): t = _c01(t); return 1.0 - (1.0 - t) ** 3


def ease_in_out(t): t = _c01(t); return t * t * (3.0 - 2.0 * t)


def smootherstep(t):
    """Quintic ease: zero velocity AND zero acceleration at both ends, so nothing ever snaps or stalls."""
    t = _c01(t); return t * t * t * (t * (t * 6.0 - 15.0) + 10.0)


def smooth_damp(cur, target, vel, smooth_time, dt):
    """Critically damped spring step (no overshoot, velocity-continuous when the target moves). -> (value, velocity)."""
    smooth_time = max(1e-4, smooth_time)
    omega = 2.0 / smooth_time
    x = omega * dt
    k = 1.0 / (1.0 + x + 0.48 * x * x + 0.235 * x * x * x)
    change = cur - target
    temp = (vel + omega * change) * dt
    vel = (vel - omega * temp) * k
    return target + (change + temp) * k, vel


@dataclass
class MorphFrame:
    p: float
    x: float; y: float; w: float; h: float      # the surface, in global coordinates (floats: sub-pixel smooth)
    radius: float
    alpha: float                                # opacity of the surface + its halo
    orb_k: float                                # opacity of the orb painted on top (0 = none)
    orb_scale: float

    def surface(self):
        return QRectF(self.x, self.y, self.w, self.h)

    def window(self, margin=PANEL_MARGIN, orb_rect=None):
        """The smallest window that holds the surface and its halo (plus the orb's own window while it is visible).

        Edges are rounded as EDGES (not x and width separately), so the window never wobbles by a pixel."""
        x0, y0 = int(round(self.x - margin)), int(round(self.y - margin))
        x1, y1 = int(round(self.x + self.w + margin)), int(round(self.y + self.h + margin))
        r = QRect(x0, y0, max(1, x1 - x0), max(1, y1 - y0))
        if orb_rect is not None and self.orb_k > 0.01: r = r.united(orb_rect)
        return r


def _lerp(a, b, t): return a + (b - a) * t


def compute_morph(p, a, b, outward, orb=True):
    """One frame of the transition between two surfaces given as (x, y, w, h) tuples.

    Outward (a = the orb's core, b = the final panel): the surface grows from the core's nearest corner - height
    first and a touch ahead of width, so it reads as unfolding - while it glides toward its final spot as ONE
    continuous motion (the two curves overlap and both come to a complete stop). The orb dissolves into it.

    Inward (a = the panel, b = the orb's core): the matching, slightly quicker fold; with `orb` the orb fades
    back in on top of it for the hand-over. Without `orb` (closing the overlay) the window's own fade is used.
    """
    p = _c01(float(p))
    ax, ay, aw, ah = a; bx, by, bw, bh = b
    if outward:
        if p >= 1.0:
            return MorphFrame(1.0, bx, by, bw, bh, float(PANEL_RADIUS), 1.0, 0.0, 1.0)
        g = min(1.0, p / GROW_END)
        grow = ease_out_quart(g) * 0.55 + smootherstep(g) * 0.45        # responsive start, soft landing
        glide = smootherstep((p - GLIDE_START) / (1.0 - GLIDE_START))
        gw = grow * (0.60 + 0.40 * grow)                                 # width trails height slightly
        w = _lerp(aw, bw, gw); h = _lerp(ah, bh, grow)
        right_anchored = bx + bw / 2.0 < ax + aw / 2.0
        bottom_anchored = by + bh / 2.0 < ay + ah / 2.0
        sx = (ax + aw - w) if right_anchored else ax
        sy = (ay + ah - h) if bottom_anchored else ay
        x = _lerp(sx, bx, glide); y = _lerp(sy, by, glide)
        radius = _lerp(aw / 2.0, PANEL_RADIUS, ease_out_quint(p / 0.80))
        if orb:
            d = smootherstep(p / ORB_FADE_END)
            return MorphFrame(p, x, y, w, h, radius, smootherstep(p / 0.14), 1.0 - d, _lerp(1.0, ORB_SCALE_MIN, d))
        return MorphFrame(p, x, y, w, h, radius, 1.0, 0.0, 1.0)
    e = smootherstep(p)
    x, y, w, h = _lerp(ax, bx, e), _lerp(ay, by, e), _lerp(aw, bw, e), _lerp(ah, bh, e)
    radius = _lerp(PANEL_RADIUS, bw / 2.0, e)
    if orb:
        d = smootherstep((p - 0.45) / 0.55)
        alpha = 1.0 - smootherstep((p - 0.80) / 0.20)
        return MorphFrame(p, x, y, w, h, radius, alpha, d, _lerp(ORB_SCALE_MIN, 1.0, d))
    return MorphFrame(p, x, y, w, h, radius, 1.0, 0.0, 1.0)


def _alpha(color, alpha):
    c = QColor(color); c.setAlpha(max(0, min(255, int(alpha)))); return c


def paint_panel_frame(painter, rect, radius, accent, hover=0.0):
    """The accent halo + soft shadow that make the panel read as the orb's light (scaled by painter opacity).

    `hover` (0..1) is the chat's hover ease: the halo widens a little and the shadow grows and drops further,
    which reads as the surface floating a few pixels above the desktop. Nothing is scaled or moved, so the
    effect cannot interfere with clicking, selecting, typing or scrolling.
    """
    hv = max(0.0, min(1.0, float(hover)))
    rect = QRectF(rect)
    painter.setPen(Qt.PenStyle.NoPen)
    halo = 6 + int(round(3 * hv))
    for i in range(halo, 0, -1):
        painter.setBrush(_alpha(accent, (20 + 10 * hv) * (1 - (i - 1) / halo) ** 2))
        painter.drawRoundedRect(rect.adjusted(-i, -i, i, i), radius + i, radius + i)
    depth, drop = 10 + int(round(4 * hv)), 4 + 5 * hv
    for i in range(depth):
        painter.setBrush(QColor(0, 0, 0, int((34 + 14 * hv) * (1 - i / depth) ** 2)))
        painter.drawRoundedRect(rect.adjusted(-i, -i + drop, i, i + drop), radius + i, radius + i)
    if hv > 0.01:                                   # a fine top rim: the lit edge of a lifted surface
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(_alpha(accent.lighter(150), 72 * hv), 1))
        painter.drawRoundedRect(rect.adjusted(.5, .5, -.5, -.5), max(1.0, radius - .5), max(1.0, radius - .5))


def paint_ghost_surface(painter, rect, radius, surface):
    """Exactly the surface #panel is styled with, painted at the interpolated size during the morph."""
    rect = QRectF(rect)
    fill = QLinearGradient(rect.topLeft(), rect.bottomLeft())
    fill.setColorAt(0, surface["top"]); fill.setColorAt(1, surface["bot"])
    rad = max(0.0, min(float(radius), rect.height() / 2, rect.width() / 2))
    painter.setBrush(fill); painter.setPen(Qt.PenStyle.NoPen); painter.drawRoundedRect(rect, rad, rad)
    painter.setBrush(Qt.BrushStyle.NoBrush); painter.setPen(QPen(surface["edge"], 1))
    painter.drawRoundedRect(rect.adjusted(.5, .5, -.5, -.5), max(0.0, rad - .5), max(0.0, rad - .5))


def paint_bloom(painter, origin, size, accent, bloom):
    """Light spilling out of the orb while the chat unfolds (fades as the surface reaches full size)."""
    if bloom <= 0: return
    c = QPointF(origin); rad = 60 + 340 * ease_out_quart(bloom)
    c.setX(max(6.0, min(c.x(), size.width() - 6.0))); c.setY(max(6.0, min(c.y(), size.height() - 6.0)))
    g = QRadialGradient(c, rad)
    k = (1 - bloom) ** 1.8 * smootherstep(bloom / 0.10)          # fades in over the first instant, then out
    g.setColorAt(0, _alpha(accent.lighter(150), 120 * k))
    g.setColorAt(.55, _alpha(accent, 60 * k))
    g.setColorAt(1, QColor(accent.red(), accent.green(), accent.blue(), 0))
    painter.setPen(Qt.PenStyle.NoPen); painter.setBrush(g); painter.drawEllipse(c, rad, rad)


def paint_orb_handoff(painter, center, radius, accent, aura, clock, k, scale, think=0.0, glow=1.0):
    """The real orb, painted over the morphing surface: it dissolves into the chat (or condenses back out of it).

    It uses the very same painter as the collapsed orb, with the orb's own clock and state, so the hand-over
    between the painted copy and the live widget is seamless."""
    if k <= 0.003: return
    painter.save()
    painter.setOpacity(painter.opacity() * _c01(k))
    painter.translate(center); painter.scale(scale, scale); painter.translate(-center.x(), -center.y())
    paint_black_hole(painter, center, radius, accent, aura, clock, think=think, glow=glow)
    painter.restore()


def fade_panel_in(widget, parent, ms=FADE_MS, done=None):
    """Fade a widget in with a temporary opacity effect. Returns the animation (the caller keeps/stops it)."""
    eff = QGraphicsOpacityEffect(widget); eff.setOpacity(0.0); widget.setGraphicsEffect(eff)
    a = QVariantAnimation(parent); a.setStartValue(0.0); a.setEndValue(1.0); a.setDuration(ms)
    a.setEasingCurve(QEasingCurve.Type.OutCubic)

    def step(v):
        try: eff.setOpacity(float(v))
        except RuntimeError: pass                                # the effect was already released

    a.valueChanged.connect(step)
    if done: a.finished.connect(done)
    a.start()
    return a


__all__ = [n for n in globals() if not n.startswith('__')]
