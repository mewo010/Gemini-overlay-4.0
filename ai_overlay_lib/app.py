"""Application controller: tray, hotkeys, updates, crash containment and the main entry point."""
import traceback

from .core import *
from .accounts import *
from .system import *
from .voice import *
from .connectors import *
from .chat import *
from .dialogs import *

# ---------- crash containment ----------
# PyQt6 prints an unhandled exception raised inside a slot and then aborts the whole process (qFatal). That is
# what made the app vanish at random. Two layers now prevent it:
#   1. SafeApplication.notify() wraps every event dispatch, so an exception in a Python slot is logged and the
#      event loop keeps running instead of terminating the app;
#   2. sys.excepthook / threading.excepthook catch the rest (main thread and worker threads) and log them.
# The user sees a non-fatal notice, never a closed window.
CRASH_LOG = os.path.join(BASE, "crash.log")


def log_crash(text):
    """Append a traceback to crash.log (rotated at 512 KB). Never raises, never touches user data."""
    try:
        if os.path.isfile(CRASH_LOG) and os.path.getsize(CRASH_LOG) > 512 * 1024:
            try: os.replace(CRASH_LOG, CRASH_LOG + ".1")
            except Exception: pass
        with open(CRASH_LOG, "a", encoding="utf-8") as f:
            f.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n{text}\n")
    except Exception:
        pass


def _error_line(text):
    lines = [ln for ln in str(text or "").strip().splitlines() if ln.strip()]
    return (lines[-1] if lines else "unknown error")[:180]


class SafeApplication(QApplication):
    """QApplication whose event dispatch can never kill the process with an unhandled exception."""

    def __init__(s, argv):
        super().__init__(argv)
        s.error_handler = None

    def report(s, text=None):
        text = text or traceback.format_exc()
        log_crash(text)
        if s.error_handler:
            try: s.error_handler(text)
            except Exception: pass

    def notify(s, receiver, event):
        try:
            return super().notify(receiver, event)
        except Exception:
            s.report()
            return False


def _thread_excepthook(args):
    """A crashed worker thread is logged (the UI already has request-level fallbacks for its results)."""
    try:
        text = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        log_crash(f"[thread {getattr(args.thread, 'name', '?')}]\n{text}")
    except Exception:
        pass


# ---------- update check (GitHub Releases) ----------
def _vtuple(v): return tuple(int(x) for x in re.findall(r"\d+", str(v))[:4]) or (0,)


def latest_release():
    """Highest-numbered published release (drafts ignored) if it is newer than this app, else None."""
    r = SESSION.get(f"https://api.github.com/repos/{GITHUB_REPO}/releases", params={"per_page": 15}, timeout=10, headers={"Accept": "application/vnd.github+json"})
    r.raise_for_status()
    rels = [j for j in r.json() if not j.get("draft") and j.get("tag_name")]
    if not rels: return None
    j = max(rels, key=lambda x: _vtuple(x["tag_name"])); tag = str(j["tag_name"])
    if _vtuple(tag) > _vtuple(APP_VERSION): return {"version": tag.lstrip("vV"), "page": j.get("html_url"), "notes": str(j.get("body") or "")}
    return None


def delete_self_after_exit():
    """Packaged .exe only: a hidden helper deletes this old exe as soon as the app has closed (settings/memory/vault files are kept)."""
    if not FROZEN or sys.platform != "win32": return
    exe = sys.executable
    subprocess.Popen(f'for /l %i in (1,1,15) do (del /f /q "{exe}" >nul 2>&1 & if not exist "{exe}" exit /b & ping -n 2 127.0.0.1 >nul)',
                     shell=True, creationflags=NO_WINDOW)


# ---------- app controller ----------
class App(QObject):
    toggle = pyqtSignal(); summ = pyqtSignal(); area = pyqtSignal(); stop = pyqtSignal(); update_found = pyqtSignal(object)

    def __init__(s, qapp):
        super().__init__()
        s.cfg = load_cfg(); s.memory = Memory(MEM_PATH); s.vault = Vault(VAULT_PATH)
        s.vault.session_min = int(s.cfg.get("vault_session_min", 5)); s.ov = Overlay(s.cfg, s.memory, s.vault); s.settings = Settings(s)
        s.ov.blocked = lambda: s.settings.isVisible() or bool(s.settings.recording)
        QGuiApplication.instance().screenAdded.connect(lambda _: s.on_screens_changed())
        QGuiApplication.instance().screenRemoved.connect(lambda _: s.on_screens_changed())
        s.toggle.connect(s.ov.toggle); s.summ.connect(s.ov.hotkey_summarize); s.area.connect(s.ov.hotkey_area)
        s.stop.connect(s.ov.emergency_stop); s.ov.open_settings.connect(s.show_settings); s.ov.open_conn.connect(lambda: s.show_settings("Connections"))
        s.ov.open_models.connect(lambda: s.show_settings("Models"))
        s.ov.local_setup_needed.connect(s.show_ollama_setup)        # never leave Local mode with only an error
        pm = QPixmap(32, 32); pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm); p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor("#8ab4f8")); p.setPen(Qt.PenStyle.NoPen); p.drawEllipse(4, 4, 24, 24); p.end()
        s.tray = QSystemTrayIcon(QIcon(pm)); m = QMenu()
        for label, fn in (("Open overlay", lambda: s.ov.open_overlay()), ("Canvas", s.ov.show_canvas), ("AI mode / set up…", s.show_setup),
                          ("Check for updates", lambda: s.check_updates(manual=True)), ("Settings", s.show_settings), ("Quit", qapp.quit)):
            a = QAction(label, m); a.triggered.connect(lambda _, fn=fn: fn()); m.addAction(a)
        s.tray.setContextMenu(m); s.tray.setToolTip("AI Overlay"); s.tray.show(); s._menu = m
        s.apply_hotkeys()
        s.update_found.connect(s.on_update_found)
        QTimer.singleShot(5000, s.check_updates); s._ut = QTimer(s); s._ut.timeout.connect(s.check_updates); s._ut.start(6 * 3600 * 1000)
        s.hub = ConnectorHub(s.cfg); s.ov.hub = s.hub
        s.hub.notice.connect(s.on_notice); s.hub.replied.connect(s.ov.on_replied); s.hub.status.connect(s.settings.on_conn_status)
        s.tray.messageClicked.connect(s.open_notifications); QTimer.singleShot(1500, s.hub.apply)
        QTimer.singleShot(0, s.ov.local.refresh_async)          # warm the runtime cache off the UI thread at startup
        if LOAD_WARNING:                                        # a damaged config was recovered, not silently reset
            QTimer.singleShot(900, lambda: s.tray.showMessage("AI Overlay - settings recovered", LOAD_WARNING,
                                                              QSystemTrayIcon.MessageIcon.Warning, 8000))
        if not s.cfg.get("setup_done"): QTimer.singleShot(350, s.start_setup)      # first run: choose local model or API
        elif not s.ov.providers(): s.show_settings()

    def on_error(s, text):
        """A caught exception: tell the user it was handled, and stay alive."""
        first = _error_line(text)
        try: s.ov.note.emit("Recovered from an error: " + first)
        except Exception: pass
        try: s.tray.showMessage("AI Overlay - error caught", "The app kept running. " + first,
                                QSystemTrayIcon.MessageIcon.Warning, 6000)
        except Exception: pass

    def show_ollama_setup(s, auto=True):
        """Open the guided local-runtime setup (install -> start -> pull), reusing an open dialog."""
        d = getattr(s, "_ollama_dlg", None)
        if d is not None and d.isVisible():
            d.raise_(); d.activateWindow(); return d
        s._ollama_dlg = OllamaSetupDialog(s, None, autostart=bool(auto))
        s._ollama_dlg.finished.connect(lambda _=0: s.ov.update_mode())
        s._ollama_dlg.show(); s._ollama_dlg.raise_(); s._ollama_dlg.activateWindow()
        return s._ollama_dlg

    # ---------- connected apps ----------
    def on_notice(s, n):
        s.ov.add_notice(n)
        if not s.ov.is_open(): s.tray.showMessage(f"{n.app}: {n.title}"[:60], n.body[:120], QSystemTrayIcon.MessageIcon.Information, 5000)

    def open_notifications(s):
        if not s.ov.is_open(): s.ov.open_overlay(listen=False, full=True); s.ov._notice_only = True     # opened only to read them: closing them hides it again
        s.ov.toggle_drawer(True)

    # ---------- updates ----------
    def check_updates(s, manual=False):
        if "YOUR_NAME" in GITHUB_REPO:
            if manual: QMessageBox.information(None, "Updates", "Set GITHUB_REPO at the top of the script first (for example \"john/ai-overlay\").")
            return
        if not manual and (not FROZEN or not s.cfg.get("auto_update", True)): return      # no automatic nagging while running from source
        threading.Thread(target=s._check_thread, args=(manual,), daemon=True).start()

    def _check_thread(s, manual):
        try: info = latest_release(); s.update_found.emit({"manual": manual, **info} if info else {"manual": manual, "uptodate": True})
        except Exception as ex: s.update_found.emit({"manual": manual, "error": str(ex)})

    def on_update_found(s, info):
        manual = info.get("manual")
        if info.get("error"):
            if manual: QMessageBox.warning(None, "Updates", f"Couldn't check for updates:\n{info['error']}")
            return
        if info.get("uptodate"):
            if manual: QMessageBox.information(None, "Updates", f"You're up to date (version {APP_VERSION}).")
            return
        v = str(info["version"])
        if not manual and v == s.cfg.get("skipped_version"): return
        box = QMessageBox(); box.setWindowTitle("Update available"); box.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        old = "This old version will be deleted when the app closes. Save the new .exe in this same folder to keep your settings and memory." if FROZEN else ""
        box.setText(f"A new version ({v}) is available. You have {APP_VERSION}.\n\n{info['notes'][:300]}\n\n{old}")
        yes = box.addButton("Download new version", QMessageBox.ButtonRole.AcceptRole); box.addButton("Later", QMessageBox.ButtonRole.RejectRole)
        skip = box.addButton("Skip this version", QMessageBox.ButtonRole.DestructiveRole); box.exec()
        if box.clickedButton() is skip: s.cfg["skipped_version"] = v; save_cfg(s.cfg); return
        if box.clickedButton() is not yes: return
        webbrowser.open(str(info.get("page") or f"https://github.com/{GITHUB_REPO}/releases/latest"))
        if FROZEN: delete_self_after_exit(); QGuiApplication.instance().quit()

    def on_screens_changed(s):
        s.settings.refresh_displays(); s.ov.apply_display()

    def show_setup(s):
        """The startup screen, also reachable from the tray and Settings > Models. True when the user finished it."""
        w = SetupWizard(s)
        ok = bool(w.exec())
        if ok:
            s.ov.update_mode()
            try: s.settings.models.load(); s.settings.models.refresh()
            except Exception: pass
            s.ov.note.emit("Using " + s.ov.backend_name())
        return ok

    def start_setup(s):
        if s.show_setup(): return
        if not s.ov.providers() and not s.ov.local.selected_path(): s.show_settings("Models")   # nothing usable yet: let them add a key or model

    def show_settings(s, page=None):
        w = s.settings
        if isinstance(page, str) and page in w.PAGES: w.nav.setCurrentRow(w.PAGES.index(page))
        if w.isMinimized(): w.showNormal()
        sc = resolve_screen(s.cfg)
        if not w.isVisible(): place_on(w, sc); w.move(sc.availableGeometry().center() - w.rect().center())
        w.show(); w.raise_(); w.activateWindow(); force_foreground(w)

    def _clear_hotkeys(s):
        for h in getattr(s, "_hk", []):
            try: keyboard.remove_hotkey(h)
            except Exception: pass
        s._hk = []

    def pause_hotkeys(s): s._clear_hotkeys()

    def apply_hotkeys(s):
        s._clear_hotkeys(); bad = []
        for key, sig in (("hk_toggle", s.toggle), ("hk_summarize", s.summ), ("hk_area", s.area), ("hk_stop", s.stop)):
            c = s.cfg.get(key)
            if not c: continue
            try: s._hk.append(keyboard.add_hotkey(c, sig.emit))
            except Exception: bad.append(c)
        if bad: s.tray.showMessage("AI Overlay", "Couldn't register: " + ", ".join(bad))


def main():
    qapp = SafeApplication(sys.argv); qapp.setQuitOnLastWindowClosed(False)
    app = App(qapp)
    qapp.error_handler = app.on_error                             # a caught slot error becomes a notice, not an exit
    sys.excepthook = lambda t, v, tb: qapp.report("".join(traceback.format_exception(t, v, tb)))
    threading.excepthook = _thread_excepthook
    if LOAD_WARNING: log_crash("[config] " + LOAD_WARNING)
    sys.exit(qapp.exec())


if __name__ == "__main__":
    main()

# One flat namespace across the package (it was split out of a single file); exporting
# everything, including the private helpers, keeps the behaviour identical.
__all__ = [n for n in globals() if not n.startswith('__')]
