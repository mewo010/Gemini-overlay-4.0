"""Chat/orb morph maths: no window needed. Checks the surface path, the hand-over and the height spring."""
import os, sys, types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if "sounddevice" not in sys.modules:
    try: import sounddevice  # noqa: F401
    except Exception:
        sd = types.ModuleType("sounddevice"); sd.InputStream = sd.RawOutputStream = sd.RawInputStream = object
        sys.modules["sounddevice"] = sd

from PyQt6.QtCore import QRect, QRectF
from PyQt6.QtGui import QColor, QImage, QPainter
from ai_overlay_lib import chat_animation as ca

fails = []


def check(name, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + name + (("  :: " + str(detail)) if detail and not cond else ""))
    if not cond: fails.append(name)


core = (1779.0, 979.0, 42.0, 42.0)               # the orb's event horizon (bottom-right dock)
panel = (900.0, 600.0, 1008.0, 100.0)            # the chat panel it unfolds into

a, z = ca.compute_morph(0.0, core, panel, True), ca.compute_morph(1.0, core, panel, True)
check("unfold starts as the orb core, orb fully visible", (a.w, a.h) == (42.0, 42.0) and a.orb_k == 1.0)
check("unfold ends exactly on the panel", (z.x, z.y, z.w, z.h) == panel and z.orb_k == 0.0)
w = z.window(16, QRect(1731, 931, 96, 96))
check("final window is panel + margin (no snap at the reveal)", (w.x(), w.y(), w.width(), w.height()) == (884, 584, 1040, 132))

prev, ok, steps = None, True, 0.0
for i in range(1001):
    f = ca.compute_morph(i / 1000, core, panel, True)
    if prev:
        ok &= f.w >= prev.w - 1e-9 and f.h >= prev.h - 1e-9
        steps = max(steps, abs(f.x - prev.x), abs(f.w - prev.w))
    prev = f
check("surface only ever grows, and moves smoothly", ok and steps < 4.0)

# ---------- the chat must emerge FROM the orb, not appear beside it ----------
ocx, ocy = core[0] + core[2] / 2, core[1] + core[3] / 2
f = ca.compute_morph(0.02, core, panel, True)
check("the unfold starts centred on the orb's disc",
      abs(f.x + f.w / 2 - ocx) < 0.5 and abs(f.y + f.h / 2 - ocy) < 0.5, (f.x + f.w / 2 - ocx, f.y + f.h / 2 - ocy))
f = ca.compute_morph(0.30, core, panel, True)
check("it grows outward from the orb on all four sides",
      f.x < core[0] - 1 and f.y < core[1] - 1 and f.x + f.w > core[0] + core[2] + 1 and f.y + f.h > core[1] + core[3] + 1,
      (f.x, f.y, f.x + f.w, f.y + f.h))
check("it is still centred on the orb while it first grows", abs(f.x + f.w / 2 - ocx) < 25, abs(f.x + f.w / 2 - ocx))
f = ca.compute_morph(0.55, core, panel, True)
check("it glides away from the orb's spot as it grows", abs(f.x + f.w / 2 - ocx) > 40, abs(f.x + f.w / 2 - ocx))
check("the first frame is fully transparent (no white flash)", ca.compute_morph(0.0, core, panel, True).alpha < 1e-9)

mirror = True
for q in (0.1, 0.25, 0.4, 0.55, 0.7, 0.85):
    o = ca.compute_morph(q, core, panel, True); c = ca.compute_morph(1.0 - q, panel, core, False)
    mirror &= all(abs(u - v) < 1e-6 for u, v in ((o.x, c.x), (o.y, c.y), (o.w, c.w), (o.h, c.h), (o.radius, c.radius)))
check("opening and closing follow the same path", mirror)

e = ca.compute_morph(1.0, panel, core, False, True)
check("fold ends on the orb core with the orb opaque and the surface gone", e.alpha < 1e-9 and abs(e.orb_k - 1) < 1e-9)

x = v = 0.0
for _ in range(100):
    x, v = ca.smooth_damp(x, 100.0, v, ca.SETTLE_TIME, 0.016); ok = x <= 100.0 + 1e-6
check("height spring settles without overshoot", ok and abs(x - 100.0) < 0.1)

# ---------- chat hover: eased, subtle, and geometry-neutral ----------
h = 0.0; prev = -1.0; mono = True
for _ in range(60):
    h = ca.hover_ease(h, 1.0, 0.016); mono &= h >= prev - 1e-9 and h <= 1.0 + 1e-9; prev = h
check("hover ease rises smoothly to its target", mono and h > 0.95, h)
x = 0.0
for _ in range(60): x = ca.hover_ease(x, 0.0, 0.016)
check("hover ease returns to rest", x < 0.01, x)
rest, full = ca.hover_margins(0.0), ca.hover_margins(1.0)
check("hover keeps the total margins (the window target cannot move)",
      rest[0] + rest[2] == full[0] + full[2] and rest[1] + rest[3] == full[1] + full[3] and rest[2] == full[2], (rest, full))
check("hover lifts the panel inside its window", full[1] < rest[1] and full[3] > rest[3], (rest, full))
check("a partial hover lifts proportionally", ca.hover_margins(0.5)[1] < rest[1] and ca.hover_margins(0.5)[1] > full[1])


def frame(hv):
    img = QImage(260, 160, QImage.Format.Format_ARGB32); img.fill(QColor(0, 0, 0, 0))
    p = QPainter(img); p.setRenderHint(QPainter.RenderHint.Antialiasing)
    ca.paint_panel_frame(p, QRectF(30, 30, 200, 100), 18, QColor("#6c8cf5"), hover=hv); p.end()
    return img


a, b = frame(0.0), frame(1.0)
check("the hover frame paints a visibly stronger elevation", a != b and b.pixelColor(30, 128).alpha() >= a.pixelColor(30, 128).alpha())

print(f"\n{'ALL PASSED' if not fails else 'FAILED: ' + ', '.join(fails)}")
sys.exit(1 if fails else 0)
