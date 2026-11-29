"""Chat/orb morph maths: no window needed. Checks the surface path, the hand-over and the height spring."""
import os, sys, types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if "sounddevice" not in sys.modules:
    try: import sounddevice  # noqa: F401
    except Exception:
        sd = types.ModuleType("sounddevice"); sd.InputStream = sd.RawOutputStream = sd.RawInputStream = object
        sys.modules["sounddevice"] = sd

from PyQt6.QtCore import QRect
from ai_overlay_lib import chat_animation as ca

fails = []


def check(name, cond):
    print(("PASS  " if cond else "FAIL  ") + name)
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

e = ca.compute_morph(1.0, panel, core, False, True)
check("fold ends on the orb core with the orb opaque and the surface gone", e.alpha < 1e-9 and abs(e.orb_k - 1) < 1e-9)

x = v = 0.0
for _ in range(100):
    x, v = ca.smooth_damp(x, 100.0, v, ca.SETTLE_TIME, 0.016); ok = x <= 100.0 + 1e-6
check("height spring settles without overshoot", ok and abs(x - 100.0) < 0.1)

print(f"\n{'ALL PASSED' if not fails else 'FAILED: ' + ', '.join(fails)}")
sys.exit(1 if fails else 0)
