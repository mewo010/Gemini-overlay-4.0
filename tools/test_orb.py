"""Orb render checks: one pure black disc, one soft aura, and nothing else.

These are pixel checks on the real painter. They prove the requested design literally: the disc is pure black
at every point inside the horizon, the light falls off monotonically at every angle outside it (so there is no
ring, disk, arc or outline to find), the aura surrounds the circle evenly, and the two colours are independent.
"""
import math, os, sys, types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if "sounddevice" not in sys.modules:
    try: import sounddevice  # noqa: F401
    except Exception:
        sd = types.ModuleType("sounddevice"); sd.InputStream = sd.RawOutputStream = sd.RawInputStream = object
        sys.modules["sounddevice"] = sd

from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtWidgets import QApplication
from ai_overlay_lib.orb_animation import paint_black_hole, AIOrb, Orb

app = QApplication.instance() or QApplication([])
fails, passed = [], [0]


def check(name, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + name + (("  :: " + str(detail)) if detail and not cond else ""))
    if cond: passed[0] += 1
    else: fails.append(name)


SIZE, R = 260, 48
C = QPointF(SIZE / 2.0, SIZE / 2.0)


def render(accent, aura, **kw):
    img = QImage(SIZE, SIZE, QImage.Format.Format_ARGB32)
    img.fill(QColor(0, 0, 0, 0))
    p = QPainter(img); p.setRenderHint(QPainter.RenderHint.Antialiasing)
    paint_black_hole(p, C, R, QColor(accent), QColor(aura), kw.pop("clock", 1.7), **kw)
    p.end()
    return img


def at(img, rad, deg=0.0):
    a = math.radians(deg)
    c = img.pixelColor(int(round(C.x() + rad * math.cos(a))), int(round(C.y() + rad * math.sin(a))))
    return c.red(), c.green(), c.blue(), c.alpha()


def around(img, rad, n=24):
    return [at(img, rad, 360.0 * i / n)[3] for i in range(n)]


red_blue = render("#ff3355", "#2255ff")          # red orb colour, blue aura
aura_blue = "#2255ff"


# ---------- 1. the black centre: pure black, flat, over the whole disc ----------
inner, bad = [], []
for i in range(24):
    for frac in (0.0, 0.35, 0.7, 0.93):
        px = at(red_blue, R * frac, 15.0 * i)
        inner.append(px)
        if px != (0, 0, 0, 255): bad.append((round(R * frac, 1), 15 * i, px))
check("the event horizon is pure black across the whole disc", not bad, bad[:3])
check("the disc covers its full radius", at(red_blue, R * 0.90, 0.0) == (0, 0, 0, 255), at(red_blue, R * 0.90, 0.0))

# no internal detail at all: every sample inside is the exact same pixel value
check("the disc has no internal rings, shading or highlight", len(set(inner)) == 1, sorted(set(inner))[:4])


# ---------- 2. nothing but the aura outside: one smooth falloff, every angle ----------
prof, bumps = [], 0
for i in range(24):
    prev = 255
    for step in range(1, 21):                       # 1.05R .. 2.00R, sampled finely at every angle
        a = at(red_blue, R * (1.05 + 0.95 * step / 20.0), 360.0 * i / 24)[3]
        if a > prev + 2: bumps += 1                  # a brighter pixel further out would be a ring
        prev = a
        prof.append(a)
check("the light only falls off outside the disc (no ring, disk or outline)", bumps == 0, bumps)
check("the aura fades to nothing at its edge", prof[-1] <= 4 and max(prof) > 60, (prof[-1], max(prof)))

# ---------- 3. the aura surrounds the whole circle evenly ----------
ring = around(red_blue, R * 1.35)
check("the aura surrounds the circle on every side", min(ring) > 12 and max(ring) / max(1, min(ring)) < 1.15,
      (min(ring), max(ring)))

# ---------- 4. the two colours are independent ----------
blue_outer, red_outer = at(red_blue, R * 1.7), at(render("#ff3355", "#ff3355"), R * 1.7)
check("the aura follows the aura colour", blue_outer[2] > blue_outer[0] and red_outer[0] > red_outer[2],
      (blue_outer, red_outer))
other_accent = at(render("#33dd66", aura_blue), R * 1.9)      # orb colour changed only
check("changing the orb colour never changes the aura", other_accent == at(red_blue, R * 1.9),
      (at(red_blue, R * 1.9), other_accent))
inner_red, inner_green = at(red_blue, R * 1.25), at(render("#33dd66", aura_blue), R * 1.25)
check("the orb colour still shows in the inner light", inner_red != inner_green, (inner_red, inner_green))

# ---------- 5. animation changes the glow only ----------
idle, thinking = render("#6c8cf5", "#ec4899", clock=0.0), render("#6c8cf5", "#ec4899", clock=0.0, think=1.0)
check("thinking brightens the aura", at(thinking, R * 1.3)[3] > at(idle, R * 1.3)[3],
      (at(idle, R * 1.3), at(thinking, R * 1.3)))
check("the black centre never changes with the animation",
      at(thinking, R * 0.6) == (0, 0, 0, 255) and
      at(render("#6c8cf5", "#ec4899", clock=3.0, think=1.0, glow=1.4, waves=1.0, level=0.9), R * 0.6) == (0, 0, 0, 255))

# ---------- 6. the same renderer feeds the chat's small orb and the overlay orb ----------
a = Orb(); a.set_colors(QColor("#8b5cf6"), QColor("#0ea5e9")); shot = a.grab()
check("the chat orb renders at its fixed size", (not shot.isNull()) and a.width() == 46 and a.height() == a.width(),
      (shot.size(), a.size()))
big = AIOrb(96, "#10b981", "#ec4899"); before = big.width(); big.set_colors(QColor("#f97316"), QColor("#94a3b8"))
check("the overlay orb keeps its configured size after a colour change",
      big.width() == before == 96 and not big.grab().isNull(), big.size())

smoke = render("#6c8cf5", "#ec4899", think=1.0, glow=1.4, waves=1.0, level=0.8, burst=1.0)
check("every animated state (thinking / speaking / opening) renders", not smoke.isNull() and at(smoke, 0.0)[3] > 0)

print("\n%d PASS / %d FAIL" % (passed[0], len(fails)))
sys.exit(1 if fails else 0)
