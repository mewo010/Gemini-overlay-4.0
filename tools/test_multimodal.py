"""Screen control + manual image attachment in one request (parts, Gemini conversion, worker wiring, four modes)."""
import copy, json, os, sys, tempfile, types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if "sounddevice" not in sys.modules:
    try: import sounddevice  # noqa: F401
    except Exception:
        sd = types.ModuleType("sounddevice"); sd.InputStream = sd.RawOutputStream = sd.RawInputStream = object
        sys.modules["sounddevice"] = sd

from PyQt6.QtGui import QColor, QImage, QPixmap
from PyQt6.QtWidgets import QApplication
from ai_overlay_lib import core, chat, ai
from ai_overlay_lib.accounts import Usage, Memory, Vault

app = QApplication.instance() or QApplication([])
fails, passed = [], [0]


def check(name, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + name + (("  :: " + str(detail)) if detail and not cond else ""))
    if cond: passed[0] += 1
    else: fails.append(name)


def texts(parts):
    return [p.get("text", "") for p in parts if p.get("type") == "text"]


def images(parts):
    return [p["image_url"]["url"] for p in parts if p.get("type") == "image_url"]


# ---------- message parts: four supported modes ----------
t_only = ai.build_parts("hello")
check("text only produces no images", not images(t_only) and len(t_only) == 1)

img_only = ai.build_parts(None, attach_b64="AAAA")
check("image attachment only produces one image", len(images(img_only)) == 1 and images(img_only)[0].endswith("AAAA"))

scr_only = ai.build_parts("look", screen_b64="SSSS")
check("screen only produces one image", len(images(scr_only)) == 1 and images(scr_only)[0].endswith("SSSS"))

both = ai.build_parts("compare these", screen_b64="SSSS", attach_b64="AAAA")
imgs = images(both)
check("screen + attachment produces BOTH images", len(imgs) == 2 and imgs[0].endswith("AAAA") and imgs[1].endswith("SSSS"), imgs)
labels = texts(both)
check("both images are labelled so the model can tell them apart",
      any("IMAGE THE USER ATTACHED" in t for t in labels) and any("CURRENT SCREEN CAPTURE" in t for t in labels), labels)
check("the attachment is described before the screen capture",
      json.dumps(both).index("USER ATTACHED") < json.dumps(both).index("SCREEN CAPTURE"), json.dumps(both)[:200])

# ---------- Gemini native conversion keeps both inline images, in order ----------
body = ai.build_body({"max_tokens": 50}, {"model": "gemini-2.5-flash"}, "sys", [], both)
gb = ai.gemini_body(body, "gemini-2.5-flash")
parts = gb["contents"][0]["parts"]
inline = [p["inlineData"]["data"] for p in parts if "inlineData" in p]
check("Gemini receives two inline images in the same request", inline == ["AAAA", "SSSS"], inline)
check("Gemini keeps the distinguishing labels", any("USER ATTACHED" in p.get("text", "") for p in parts)
      and any("SCREEN CAPTURE" in p.get("text", "") for p in parts))

# ---------- worker wiring: what the provider actually receives ----------
def overlay(providers):
    chat.USAGE_PATH = os.path.join(tempfile.mkdtemp(), "usage.json")
    cfg = copy.deepcopy(core.DEFAULTS); cfg["providers"] = copy.deepcopy(providers); core.normalize_providers(cfg)
    ov = chat.Overlay(cfg, Memory(os.path.join(tempfile.mkdtemp(), "memory.json")), Vault(os.path.join(tempfile.mkdtemp(), "vault.bin")))
    ov.speaker.enabled = lambda: False
    return ov


def screen_img(w=40, h=24):
    i = QImage(w, h, QImage.Format.Format_RGB32); i.fill(QColor("#123456")); return i


def attach_img(w=16, h=16):
    i = QImage(w, h, QImage.Format.Format_RGB32); i.fill(QColor("#abcdef")); return i


P = {"id": "cfg-m", "name": "Mock Vision", "enabled": True, "key": "k", "model": "m",
     "url": "http://127.0.0.1:9/never", "vision": True, "audio": False}


def worker(prov, img=None, attach=None, screen=False):
    ov = overlay([prov]); ov.req = 1
    seen = {}
    real = chat.stream_chat
    def fake(p, body, headers, **kw):
        seen["body"] = body; seen["diag"] = kw.get("diag")
        kw["on_open"]({}); kw["on_first"](); kw["on_delta"]("ok"); return "ok"
    try:
        chat.stream_chat = fake
        ov.worker_run(1, dict(text="compare", audio=None, img=img, attach=attach, kind="chat",
                              screen=screen, history=[], system="sys"), [prov])
    finally:
        chat.stream_chat = real
    return ov, seen


ov, seen = worker(P, img=screen_img(), attach=attach_img(), screen=True)
parts = seen["body"]["messages"][-1]["content"]
imgs = [p for p in parts if p.get("type") == "image_url"]
check("worker sends BOTH visual inputs when Screen control is on and an image is attached", len(imgs) == 2, parts)
check("the two images carry different data (attachment was not replaced by the screen)", imgs[0]["image_url"]["url"] != imgs[1]["image_url"]["url"])
check("worker labelled both images", any("USER ATTACHED" in p.get("text", "") for p in parts)
      and any("SCREEN CAPTURE" in p.get("text", "") for p in parts))
check("the request still succeeds with both images", ov.reply == "ok", ov.reply)

ov, seen = worker(P, attach=attach_img())
parts = seen["body"]["messages"][-1]["content"]
check("image only (no Screen control) still sends one image", sum(1 for p in parts if p.get("type") == "image_url") == 1)
check("image only is not described as a screen capture", not any("SCREEN CAPTURE" in p.get("text", "") for p in parts))

ov, seen = worker(P, img=screen_img(), screen=True)
parts = seen["body"]["messages"][-1]["content"]
check("Screen control only still sends one image", sum(1 for p in parts if p.get("type") == "image_url") == 1)
check("screen only is described as the current screen capture", any("SCREEN CAPTURE" in p.get("text", "") for p in parts))

ov, seen = worker(P)
parts = seen["body"]["messages"][-1]["content"]
check("text only still sends no images", not [p for p in parts if p.get("type") == "image_url"])

# a provider without vision must skip, not silently drop one image
novis = dict(P, id="cfg-nv", name="No Vision", vision=False)
ov = overlay([novis]); ov.req = 1
real = chat.stream_chat
chat.stream_chat = lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not be called"))
try:
    ov.worker_run(1, dict(text="x", audio=None, img=screen_img(), attach=attach_img(), kind="chat",
                          screen=True, history=[], system="s"), [novis])
finally:
    chat.stream_chat = real
check("a provider without vision is skipped when either image is present", "no image support" in ov.reply, ov.reply)

# ---------- Screen control and attachments are not mutually exclusive ----------
ov = overlay([P])
ov.set_region(QPixmap.fromImage(attach_img()), title="Image attached to this message")
kept = ov.region
ov.b_scr.setChecked(True)                       # the real toggle path
check("enabling Screen control does not clear the attached image", ov.region is kept and ov.b_scr.isChecked())
check("the chip still names the attachment", "Image attached" in ov._chip_title.text(), ov._chip_title.text())

# user_ask with Screen control on: the fresh capture and the attachment travel together
ov = overlay([P]); ov.b_scr.setChecked(True)
ov.set_region(QPixmap.fromImage(attach_img()), title="Image attached to this message")
kept = ov.region
called = {}
ov.snap_screen = lambda cb: cb(screen_img())
ov.ask = lambda **kw: called.update(kw)
ov.user_ask(text="compare this with my screen")
check("user_ask passes the screen capture AND the attachment",
      called.get("pix") is not None and called.get("attach") is not None and called.get("screen") is True, called)
check("the manual attachment is preserved (same object)", called.get("attach") is kept)
check("the attached image survives Screen control in the real request", ov.region is kept)

# the attach button loads a real image file without disturbing Screen control
import tempfile
folder = tempfile.mkdtemp(); good = os.path.join(folder, "shot.png")
attach_img(64, 48).save(good)
bad = os.path.join(folder, "notes.txt"); open(bad, "w").write("not an image")


class FakeDialog:
    path = good
    @staticmethod
    def getOpenFileName(*a, **k): return FakeDialog.path, ""


real_dialog = chat.QFileDialog
chat.QFileDialog = FakeDialog
try:
    ov = overlay([P]); ov.b_scr.setChecked(True)
    ov.attach_file()
    check("the attach button loads an image into the message", ov.region is not None and not ov.region.isNull(), ov.region)
    check("attaching an image does not clear Screen control", ov.b_scr.isChecked())
    check("the attachment is labelled and has no screen mapping",
          "Image attached" in ov._chip_title.text() and ov.region_rect is None, ov._chip_title.text())
    ov2 = overlay([P]); ov2.attach_file()
    check("attaching an image works with Screen control off", ov2.region is not None and ov2.region_rect is None)
    FakeDialog.path = bad; ov3 = overlay([P]); ov3.attach_file()
    check("an unreadable file is refused, not attached", ov3.region is None)
    FakeDialog.path = os.path.join(folder, "missing.png"); ov4 = overlay([P]); ov4.attach_file()
    check("a missing file is refused, not attached", ov4.region is None)
finally:
    chat.QFileDialog = real_dialog

# text-only user_ask must not invent an attachment
called.clear(); ov.region = None
ov.b_scr.setChecked(False)                      # Screen control off: a plain text request
ov.user_ask(text="hello")
check("text-only requests carry no attachment", called.get("attach") is None and called.get("pix") is None, called)

print("\n%d PASS / %d FAIL" % (passed[0], len(fails)))
sys.exit(1 if fails else 0)
