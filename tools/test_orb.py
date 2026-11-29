"""Orb render checks: the 2D black hole's flat centre, independent aura, energy core and widget sizing.

These are pixel checks on the real painter, not a screenshot review: they prove the centre stays dark, the aura
colour is independent from the energy colour, and the orb still renders at its configured size.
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
    paint_black_hole(p, C, R, QColor(accent), QColor(aura), 1.7, **kw)
    p.end()
    return img


def px(img, x, y):
    c = img.pixelColor(int(round(x)), int(round(y)))
    return c.red(), c.green(), c.blue(), c.alpha()


red_blue = render("#ff3355", "#2255ff")          # red energy core, blue aura
check("the event horizon has a flat dark centre", max(px(red_blue, C.x(), C.y())[:3]) < 44, px(red_blue, C.x(), C.y()))
# the centre must be dark at several points, not just one authored pixel
dark = [max(px(red_blue, C.x() + dx, C.y() + dy)[:3]) for dx, dy in ((0, 0), (6, 0), (0, 7), (-7, -4))]
check("the dark centre covers the whole middle of the disc", max(dark) < 60, dark)

outer = px(red_blue, C.x() + 1.86 * R, C.y())
check("the aura is visible around the orb", outer[3] > 0 and outer[2] > outer[0], outer)
aura_red = render("#ff3355", "#ff3355")          # aura changed only
outer2 = px(aura_red, C.x() + 1.86 * R, C.y())
check("the aura colour is independent from the energy colour", outer2[0] > outer2[2] and outer2[0] > outer[0], (outer, outer2))

core_red = px(render("#ff3355", "#2255ff"), C.x() + 0.60 * R, C.y())
core_green = px(render("#33dd66", "#2255ff"), C.x() + 0.60 * R, C.y())
check("the energy core follows the accent colour", core_red[0] > core_red[1] and core_green[1] > core_green[0], (core_red, core_green))

# the same renderer is used for the chat's small orb and the collapsed overlay orb
a = Orb(); a.set_colors(QColor("#8b5cf6"), QColor("#0ea5e9")); shot = a.grab()
check("the chat orb renders at its fixed size", (not shot.isNull()) and a.width() == 46 and a.height() == a.width(), (shot.size(), a.size()))
big = AIOrb(96, "#10b981", "#ec4899"); before = big.width(); big.set_colors(QColor("#f97316"), QColor("#94a3b8"))
check("the overlay orb keeps its configured size after a colour change", big.width() == before == 96 and not big.grab().isNull(), big.size())

smoke = render("#6c8cf5", "#ec4899", think=1.0, glow=1.4, waves=1.0, level=0.8, burst=1.0)
check("the animated states (thinking / speaking / opening) render", not smoke.isNull() and px(smoke, C.x(), C.y())[3] > 0)

print("\n%d PASS / %d FAIL" % (passed[0], len(fails)))
sys.exit(1 if fails else 0)
