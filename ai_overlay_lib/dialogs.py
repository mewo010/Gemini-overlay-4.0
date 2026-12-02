"""Settings and local data dialogs (providers, memory, vault, preferences)."""
from .core import *
from .accounts import *
from .system import *
from .voice import *
from .connectors import *
from .orb_animation import AIOrb
from .local_models import LocalModelManager, CATALOG, CATALOG_BY_ID, RUNTIME_LABELS, ModelError, human_size as lm_size
from .tools import whatsapp_tool, BACKEND_LABELS
from PyQt6.QtWidgets import QSlider

# ---------- settings / data dialogs ----------
DARK = """
    QDialog{background:#202124} QLabel,QCheckBox{color:#e8eaed;font:13px 'Segoe UI'}
    QLineEdit,QComboBox,QDoubleSpinBox,QSpinBox,QListWidget{background:#303134;color:#e8eaed;border:1px solid #3c4043;border-radius:8px;padding:6px;font:13px 'Segoe UI'}
    QPushButton{background:#303134;color:#e8eaed;border:none;border-radius:8px;padding:7px 14px;font:13px 'Segoe UI'}
    QPushButton:hover{background:#3c4043} QPushButton#save{background:#3b5bdb}
    QTabWidget::pane{border:1px solid #3c4043;border-radius:8px} QTabBar::tab{background:#303134;color:#e8eaed;padding:7px 14px;border-radius:6px;margin:2px}
    QTabBar::tab:selected{background:#3b5bdb}"""


class ProviderDialog(QDialog):
    def __init__(s, p=None, parent=None):
        super().__init__(parent); s.setWindowTitle("Model provider"); s.setMinimumWidth(560); s.setStyleSheet(SETTINGS_QSS); s.result_p = None; s.pid = (p or {}).get("id")
        f = QFormLayout(s)
        s.preset = QComboBox(); s.preset.addItems(list(PRESETS))
        s.name = QLineEdit(); s.url = QLineEdit(); s.url.setPlaceholderText("https://…/v1/chat/completions (OpenAI-compatible)")
        s.key = QLineEdit(); s.key.setEchoMode(QLineEdit.EchoMode.Password); s.key.setPlaceholderText("API key (leave empty for local servers)")
        s.model = QLineEdit(); s.extra = QLineEdit(); s.extra.setPlaceholderText('extra request fields as JSON, e.g. {"temperature":0.4}')
        s.vision = QCheckBox("Accepts images"); s.audio = QCheckBox("Accepts audio input"); s.enabled = QCheckBox("Enabled")
        f.addRow("Preset", s.preset); f.addRow("Name", s.name); f.addRow("Chat URL", s.url); f.addRow("API key", s.key)
        s.daily = QSpinBox(); s.daily.setRange(0, 1000000); s.daily.setSpecialValueText("unknown")
        s.daily.setToolTip("Your free daily request quota. Used to show how many requests are left (Groq reports it automatically).")
        f.addRow("Model", s.model); f.addRow("Daily request limit", s.daily); f.addRow("Extra JSON", s.extra); f.addRow("", s.vision); f.addRow("", s.audio); f.addRow("", s.enabled)
        bar = QHBoxLayout(); c = QPushButton("Cancel"); ok = QPushButton("OK"); ok.setObjectName("save"); bar.addStretch(); bar.addWidget(c); bar.addWidget(ok); f.addRow(bar)
        c.clicked.connect(s.reject); ok.clicked.connect(s.accept)
        if p:
            s.preset.blockSignals(True); s.preset.setCurrentText(p["name"] if p["name"] in PRESETS else "Custom"); s.preset.blockSignals(False)
            s.name.setText(p["name"]); s.url.setText(p["url"]); s.key.setText(p["key"]); s.model.setText(p["model"])
            s.extra.setText(json.dumps(p.get("extra") or {})); s.vision.setChecked(p.get("vision", True))
            s.audio.setChecked(p.get("audio", False)); s.enabled.setChecked(p.get("enabled", True)); s.daily.setValue(int(p.get("daily_limit", 0)))
        else: s.fill(s.preset.currentText())
        s.preset.currentTextChanged.connect(s.fill)

    def fill(s, n):
        pr = PRESETS[n]; s.name.setText(n if n != "Custom" else ""); s.url.setText(pr["url"]); s.model.setText(pr["model"])
        s.extra.setText(json.dumps(pr["extra"])); s.vision.setChecked(pr["vision"]); s.audio.setChecked(pr["audio"]); s.enabled.setChecked(True); s.daily.setValue(pr.get("daily_limit", 0))

    def accept(s):
        try:
            extra = json.loads(s.extra.text().strip() or "{}")
            if not isinstance(extra, dict): raise ValueError("must be a JSON object")
        except ValueError as ex: QMessageBox.warning(s, "Provider", f"Extra JSON is invalid: {ex}"); return
        if not s.url.text().strip().startswith("http") or not s.model.text().strip():
            QMessageBox.warning(s, "Provider", "A chat URL (http…) and a model name are required."); return
        s.result_p = {"id": s.pid or uuid.uuid4().hex,
                      "name": s.name.text().strip() or "Custom", "url": s.url.text().strip(), "key": s.key.text().strip(),
                      "model": s.model.text().strip(), "extra": extra, "vision": s.vision.isChecked(),
                      "audio": s.audio.isChecked(), "enabled": s.enabled.isChecked(), "daily_limit": s.daily.value()}
        super().accept()


class MemoryPanel(QWidget):
    """Browse / search / edit / export the assistant's long-term memory (memory.json)."""

    def __init__(s, mem, parent=None):
        super().__init__(parent); s.mem = mem; s._sig = None
        lay = QVBoxLayout(s); lay.setContentsMargins(0, 0, 0, 0); lay.setSpacing(10)
        top = QHBoxLayout(); s.count = QLabel(); s.count.setObjectName("h2"); top.addWidget(s.count); top.addStretch()
        s.search = QLineEdit(); s.search.setPlaceholderText("Search memories…"); s.search.setClearButtonEnabled(True); s.search.setMinimumWidth(220)
        top.addWidget(s.search); lay.addLayout(top)
        s.bar = QProgressBar(); s.bar.setRange(0, 100); s.bar.setTextVisible(False); s.bar.setFixedHeight(8); lay.addWidget(s.bar)
        s.budget = QLabel(); s.budget.setObjectName("hint"); s.budget.setWordWrap(True); lay.addWidget(s.budget)
        s.lst = QListWidget(); s.lst.setMinimumHeight(250); s.lst.setSpacing(2); s.lst.setWordWrap(True)
        s.lst.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection); lay.addWidget(s.lst, 1)
        row = QHBoxLayout(); s.new = QLineEdit(); s.new.setPlaceholderText("Add something for the assistant to remember…")
        s.b_add = QPushButton("Add"); s.b_add.setObjectName("save"); row.addWidget(s.new, 1); row.addWidget(s.b_add); lay.addLayout(row)
        row = QHBoxLayout(); s.b_edit = QPushButton("Edit"); s.b_del = QPushButton("Delete"); s.b_exp = QPushButton("Export…"); s.b_clr = QPushButton("Clear all")
        s.b_clr.setObjectName("danger")
        for b in (s.b_edit, s.b_del, s.b_exp): row.addWidget(b)
        row.addStretch(); row.addWidget(s.b_clr); lay.addLayout(row)
        n = QLabel("Stored in memory.json - not encrypted. Passwords and keys are refused here; use the secure vault for secrets.")
        n.setObjectName("hint"); n.setWordWrap(True); lay.addWidget(n)
        for b in s.findChildren(QPushButton): b.setAutoDefault(False)
        s.search.textChanged.connect(lambda _: s.refresh()); s.b_add.clicked.connect(s.add); s.new.returnPressed.connect(s.add)
        s.b_edit.clicked.connect(s.edit); s.lst.itemDoubleClicked.connect(lambda _: s.edit()); s.b_del.clicked.connect(s.delete)
        s.b_exp.clicked.connect(s.export); s.b_clr.clicked.connect(s.clear_all); s.lst.itemSelectionChanged.connect(s._buttons)
        s.poll = QTimer(s); s.poll.timeout.connect(s._poll); s.poll.start(1500)       # the assistant can add/forget items while this is open
        s.refresh()

    def _signature(s): return (len(s.mem.items), hash(tuple(i["text"] for i in s.mem.items)))

    def _poll(s):
        if s.isVisible() and s._signature() != s._sig: s.refresh()

    def showEvent(s, e): s.refresh(); super().showEvent(e)

    def _buttons(s):
        n = len(s.lst.selectedItems()); s.b_edit.setEnabled(n == 1); s.b_del.setEnabled(n >= 1)

    def refresh(s):
        keep = {it.data(Qt.ItemDataRole.UserRole) for it in s.lst.selectedItems()}
        total, inc, used, limit = s.mem.stats(); q = s.search.text().strip().lower(); s._sig = s._signature()
        s.lst.clear(); first_sent = total - inc
        for idx, it in enumerate(s.mem.items):
            if q and q not in it["text"].lower(): continue
            ts = it.get("ts"); date = time.strftime("%b %d, %Y", time.localtime(ts)) if ts else "unknown date"
            note = "" if idx >= first_sent else "  ·  ⚠ not sent to the model (over budget)"
            li = QListWidgetItem(f"{it['text']}\n{date}{note}"); li.setData(Qt.ItemDataRole.UserRole, idx); s.lst.addItem(li)
            if idx in keep: li.setSelected(True)
        s.count.setText(f"{total} memor{'y' if total == 1 else 'ies'}" + (f"  ·  {s.lst.count()} shown" if q else ""))
        s.bar.setValue(min(100, int(used * 100 / limit))); s.budget.setText(
            f"{used} / {limit} characters of the prompt budget used." + (f" The oldest {total - inc} won't be sent to the model." if inc < total else ""))
        s._buttons()

    def _selected_idx(s): return sorted(it.data(Qt.ItemDataRole.UserRole) for it in s.lst.selectedItems())

    def add(s):
        if not s.new.text().strip(): return
        ok, msg = s.mem.add(s.new.text())
        if not ok: QMessageBox.warning(s, "Memory", msg); return
        s.new.clear(); s.refresh(); s.lst.scrollToBottom()

    def edit(s):
        idx = s._selected_idx()
        if len(idx) != 1: return
        cur = s.mem.items[idx[0]]["text"]
        text, ok = QInputDialog.getText(s, "Edit memory", "Memory:", QLineEdit.EchoMode.Normal, cur)
        if not ok: return
        done, msg = s.mem.edit(idx[0], text)
        if not done: QMessageBox.warning(s, "Memory", msg)
        s.refresh()

    def delete(s):
        for i in reversed(s._selected_idx()): s.mem.remove_index(i)
        s.refresh()

    def clear_all(s):
        if s.mem.items and QMessageBox.question(s, "Clear memory", f"Delete all {len(s.mem.items)} memories? This can't be undone.") == QMessageBox.StandardButton.Yes:
            s.mem.clear(); s.refresh()

    def export(s):
        path, _ = QFileDialog.getSaveFileName(s, "Export memory", "memory_export.json", "JSON (*.json)")
        if path:
            try: s.mem.export(path)
            except Exception as ex: QMessageBox.warning(s, "Memory", f"Export failed: {ex}")


class MemoryDialog(QDialog):
    def __init__(s, mem, parent=None):
        super().__init__(parent); s.setWindowTitle("Long-term memory"); s.setMinimumSize(560, 520); s.setStyleSheet(SETTINGS_QSS)
        lay = QVBoxLayout(s); lay.addWidget(MemoryPanel(mem))


class VaultDialog(QDialog):
    POL = [("Ask me each time", "ask"), ("Automatically while the vault is unlocked", "auto"), ("Never - manual only", "never")]

    def __init__(s, vault, key, entries):
        super().__init__(); s.vault, s.key, s.entries, s.cur = vault, key, entries, None
        s.setWindowTitle("Secure vault"); s.setMinimumSize(800, 540); s.setStyleSheet(SETTINGS_QSS)
        root = QVBoxLayout(s); body = QHBoxLayout(); body.setSpacing(16); root.addLayout(body, 1)
        left = QVBoxLayout(); s.search = QLineEdit(); s.search.setPlaceholderText("Search logins…"); s.lst = QListWidget(); s.lst.setMinimumWidth(250)
        new = QPushButton("＋ New login"); left.addWidget(s.search); left.addWidget(s.lst, 1); left.addWidget(new); body.addLayout(left)
        right = QVBoxLayout(); f = QFormLayout(); f.setVerticalSpacing(10)
        s.label = QLineEdit(); s.label.setPlaceholderText("A name you will recognise, e.g. GitHub")
        s.site = QLineEdit(); s.site.setPlaceholderText("github.com   (several allowed, separated by commas)"); use = QPushButton("Use open website"); use.setToolTip("Reads the address of the website open in your browser")
        srow = QHBoxLayout(); srow.addWidget(s.site, 1); srow.addWidget(use)
        s.url = QLineEdit(); s.url.setPlaceholderText("Optional: the sign-in page, e.g. https://github.com/login")
        s.user = QLineEdit(); s.secret = QLineEdit(); s.secret.setEchoMode(QLineEdit.EchoMode.Password)
        show = QCheckBox("Show"); gen = QPushButton("Generate"); prow = QHBoxLayout(); prow.addWidget(s.secret, 1); prow.addWidget(show); prow.addWidget(gen)
        s.pol = QComboBox()
        for lbl, v in s.POL: s.pol.addItem(lbl, v)
        s.note = QLineEdit(); s.last = QLabel(""); s.last.setObjectName("hint")
        for lbl, w in (("Name", s.label), ("Website", srow), ("Sign-in page", s.url), ("Username / email", s.user), ("Password", prow), ("Assistant may sign in", s.pol), ("Note", s.note), ("", s.last)):
            f.addRow(lbl, w)
        right.addLayout(f); right.addWidget(hint_label("The assistant never sees the username or password: it only asks this app to sign in, and this app types them locally. "
                                                         "Two-step codes and captchas are always left to you."))
        row = QHBoxLayout(); sv = QPushButton("Save login"); sv.setObjectName("save"); dl = QPushButton("Delete"); dl.setObjectName("danger"); row.addWidget(sv); row.addWidget(dl); row.addStretch()
        right.addLayout(row); right.addStretch(1); body.addLayout(right, 1)
        bot = QHBoxLayout(); chg = QPushButton("Change master password"); cl = QPushButton("Lock && close"); cl.setObjectName("save"); bot.addWidget(chg); bot.addStretch(); bot.addWidget(cl); root.addLayout(bot)
        show.toggled.connect(lambda on: s.secret.setEchoMode(QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))
        gen.clicked.connect(s.generate); use.clicked.connect(s.use_open_site); new.clicked.connect(s.new); sv.clicked.connect(s.save); dl.clicked.connect(s.delete)
        chg.clicked.connect(s.change_pw); cl.clicked.connect(s.lock_close); s.search.textChanged.connect(lambda _: s.refresh()); s.lst.currentItemChanged.connect(lambda it, _: s.pick(it))
        for b in s.findChildren(QPushButton): b.setAutoDefault(False)
        s.idle = QTimer(s); s.idle.setSingleShot(True); s.idle.timeout.connect(s.lock_close); s.idle.start(180000)      # auto-lock after 3 quiet minutes
        s.refresh()

    def _touch(s): s.idle.start(180000)

    def refresh(s, select=None):
        q = s.search.text().strip().lower(); s.lst.blockSignals(True); s.lst.clear()
        for n in sorted(s.entries, key=str.lower):
            e = s.entries[n]; sites = ", ".join(entry_sites(n, e))
            if q and q not in n.lower() and q not in sites: continue
            mark = {"ok": "  ✓", "failed": "  ⚠"}.get(e.get("last_result", ""), "")
            it = QListWidgetItem(f"🌐  {n}" + (f"   ·   {sites}" if sites else "") + mark); it.setData(Qt.ItemDataRole.UserRole, n); s.lst.addItem(it)
            if n == select: s.lst.setCurrentItem(it)
        s.lst.blockSignals(False)

    def new(s):
        s.cur = None; s.lst.clearSelection()
        for w in (s.label, s.site, s.url, s.user, s.secret, s.note): w.clear()
        s.pol.setCurrentIndex(0); s.last.setText(""); s.label.setFocus(); s._touch()

    def pick(s, item):
        if item is None: return
        n = item.data(Qt.ItemDataRole.UserRole); e = s.entries.get(n)
        if not e: return
        s.cur = n; s.label.setText(n); s.site.setText(e.get("site", "")); s.url.setText(e.get("login_url", "")); s.user.setText(e.get("user", ""))
        s.secret.setText(e.get("secret", "")); s.note.setText(e.get("note", "")); s.pol.setCurrentIndex(max(0, s.pol.findData(e.get("ai", "ask"))))
        lr = e.get("last_result", ""); lu = e.get("last_used")
        s.last.setText((("✓ Last sign-in worked" if lr == "ok" else "⚠ Last sign-in was rejected - check the password") + (" · " + time.strftime("%d %b %H:%M", time.localtime(lu)) if lu else "")) if lr else "")
        s._touch()

    def generate(s):
        alpha = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789!@#$%^&*-_"
        s.secret.setText("".join(secrets.choice(alpha) for _ in range(20))); s.secret.setEchoMode(QLineEdit.EchoMode.Normal); s._touch()

    def use_open_site(s):
        bw = find_browser(); url = ""
        if bw and uia is not None:
            try: url = UiaPage(bw[0]).url()
            except Exception: url = ""
        k = site_key(url) if url else ""
        if not k: QMessageBox.information(s, "Vault", "I couldn't read the address of the open website. Type it in the Website box (for example github.com)."); return
        s.site.setText(k)
        if not s.label.text().strip(): s.label.setText(k.split(".")[0].capitalize())
        s._touch()

    def save(s):
        n = s.label.text().strip()
        if not n: QMessageBox.information(s, "Vault", "Give the login a name first."); return
        if n != s.cur and n in s.entries and QMessageBox.question(s, "Vault", f"“{n}” already exists. Replace it?") != QMessageBox.StandardButton.Yes: return
        old = s.entries.get(s.cur or n, {})
        if s.cur and s.cur != n: s.entries.pop(s.cur, None)
        s.entries[n] = {**old, "site": s.site.text().strip(), "login_url": s.url.text().strip(), "user": s.user.text(), "secret": s.secret.text(),
                        "note": s.note.text(), "ai": s.pol.currentData(), "created": old.get("created", int(time.time()))}
        try: s.vault.write(s.key, s.entries)
        except Exception as ex: QMessageBox.warning(s, "Vault", f"Couldn't save: {ex}"); return
        s.cur = n; s.refresh(n); s._touch()

    def delete(s):
        n = s.cur or s.label.text().strip()
        if n in s.entries and QMessageBox.question(s, "Vault", f"Delete the login “{n}”?") == QMessageBox.StandardButton.Yes:
            del s.entries[n]; s.vault.write(s.key, s.entries); s.new(); s.refresh()

    def change_pw(s):
        pw = ask_password("Change master password", "Choose a new master password (min. 10 characters).\nIt cannot be recovered if you forget it.", confirm=True, min_len=10)
        if pw:
            try: s.key = s.vault.rekey(s.entries, pw); QMessageBox.information(s, "Vault", "Master password changed.")
            except Exception as ex: QMessageBox.warning(s, "Vault", f"Couldn't change it: {ex}")

    def lock_close(s): s.vault.lock_now(); s.accept()


def open_vault_manager(vault):
    if Fernet is None: QMessageBox.warning(None, "Vault", "Install the 'cryptography' package:  pip install cryptography"); return
    if not vault.exists():
        pw = ask_password("Create vault", "Choose a master password (min. 10 characters).\nIt cannot be recovered if you forget it.", confirm=True, min_len=10)
        if not pw: return
        key, entries = vault.create(pw), {}
    else:
        got = vault_unlock(vault, "Open the secure vault.")
        if not got: return
        key, entries = got
    VaultDialog(vault, key, entries).exec()


SETTINGS_QSS = """
    QDialog{background:qlineargradient(x1:0,y1:0,x2:0.55,y2:1,stop:0 #15171e,stop:0.55 #101217,stop:1 #0c0e13)}
    QLabel,QCheckBox{color:#e7eaf3;font:13px 'Segoe UI'}
    QLabel#brand{font:700 19px 'Segoe UI';color:#fff} QLabel#ver{color:#717a90;font:11px 'Segoe UI'}
    QLabel#h1{font:700 25px 'Segoe UI';color:#fff} QLabel#sub{color:#8b93a7;font:13px 'Segoe UI'}
    QLabel#h2{font:600 14px 'Segoe UI';color:#fff} QLabel#hint{color:#8b93a7;font:12px 'Segoe UI'}
    QLabel#preview_title{color:#cfd6ea;font:600 12px 'Segoe UI'}
    QFrame#side{background:qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 #12141b,stop:1 #0b0d12);border:1px solid #1e2230;border-radius:18px}
    QFrame#card{background:qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 #1a1d26,stop:1 #161922);border:1px solid #272c3a;border-radius:16px}
    QFrame#card:hover{border:1px solid #323949}
    QFrame#sep{background:#202533;border:none}
    #nav{background:transparent;border:none;outline:0}
    #nav::item{color:#a9b1c6;padding:11px 14px;border-radius:10px;margin:1px 0;font:13px 'Segoe UI'}
    #nav::item:hover:!selected{background:#191d27;color:#e7eaf3}
    #nav::item:selected{background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #26305a,stop:1 #1c2240);color:#fff}
    QLineEdit,QComboBox,QDoubleSpinBox,QSpinBox{background:#0f1117;color:#e7eaf3;border:1px solid #2b303e;border-radius:10px;padding:8px 12px;font:13px 'Segoe UI';selection-background-color:#5b7cfa;min-height:18px}
    QLineEdit:hover,QComboBox:hover,QDoubleSpinBox:hover,QSpinBox:hover{border:1px solid #3a4152}
    QLineEdit:focus,QComboBox:focus,QDoubleSpinBox:focus,QSpinBox:focus{border:1px solid #6f8cff;background:#11141c}
    QLineEdit:disabled,QComboBox:disabled,QSpinBox:disabled,QDoubleSpinBox:disabled{color:#5c6478;background:#0c0e13;border-color:#20242f}
    QLineEdit:read-only{color:#c9d1ff}
    QComboBox::drop-down{border:none;width:28px}
    QComboBox QAbstractItemView{background:#191d27;color:#e7eaf3;border:1px solid #2b303e;border-radius:10px;selection-background-color:#2c3560;selection-color:#fff;outline:0;padding:5px}
    QCheckBox::indicator{width:18px;height:18px;border-radius:5px;border:1px solid #3a4152;background:#0f1117}
    QCheckBox::indicator:hover{border-color:#6f8cff}
    QCheckBox::indicator:checked{background:#5b7cfa;border-color:#6f8cff}
    QPushButton{background:#222634;color:#e7eaf3;border:1px solid #2f3546;border-radius:10px;padding:8px 16px;font:13px 'Segoe UI'}
    QPushButton:hover{background:#2b3140;border-color:#3a4256} QPushButton:pressed{background:#1c202c}
    QPushButton:disabled{color:#596177;background:#171a22;border-color:#232734}
    QPushButton#save{background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #5b7cfa,stop:1 #8b6cff);border:none;color:#fff;font:600 13px 'Segoe UI';padding:9px 26px}
    QPushButton#save:hover{background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #6f8cff,stop:1 #9a7dff)}
    QPushButton#ghost{background:transparent;border:none;color:#a9b1c6} QPushButton#ghost:hover{color:#fff;background:#1a1e28}
    QPushButton#danger{background:#4a2428;border:1px solid #6b2f35} QPushButton#danger:hover{background:#63303a}
    QListWidget{background:#0f1117;color:#e7eaf3;border:1px solid #2b303e;border-radius:12px;padding:5px;font:13px 'Segoe UI'}
    QListWidget::item{padding:8px 10px;border-radius:8px} QListWidget::item:hover{background:#191d27} QListWidget::item:selected{background:#2c3560;color:#fff}
    QSlider::groove:horizontal{height:5px;background:#262b39;border-radius:3px}
    QSlider::sub-page:horizontal{background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #5b7cfa,stop:1 #8b6cff);border-radius:3px}
    QSlider::handle:horizontal{width:16px;height:16px;margin:-6px 0;border-radius:8px;background:#eef1ff;border:2px solid #5b7cfa}
    QSlider::handle:horizontal:hover{background:#fff;border-color:#8b6cff}
    QProgressBar{background:#262a37;border:none;border-radius:4px;max-height:8px} QProgressBar::chunk{background:#5b7cfa;border-radius:4px}
    QScrollArea{background:transparent}
    QScrollBar:vertical{background:transparent;width:10px;margin:2px} QScrollBar::handle:vertical{background:#303546;border-radius:5px;min-height:30px}
    QScrollBar::handle:vertical:hover{background:#41475c} QScrollBar::add-line,QScrollBar::sub-line{height:0}
    QToolTip{background:#1b1e27;color:#e7eaf3;border:1px solid #2b303e;padding:6px}"""


PAGE_SUB = {"General": "Behavior, music and hotkeys", "Providers": "The AI models the assistant can use", "Models": "Local offline models: download, storage and runtime",
            "Messaging": "The WhatsApp action: transport, contacts and a real test send", "API keys": "Keys for voice and online services",
            "Voice": "How the assistant speaks and when it listens", "Display": "Where the overlay appears", "Memory": "What the assistant remembers about you",
            "Data": "Your files, vault and updates", "Connections": "Link apps, see their messages here and reply from the overlay"}


def mk_card(title, hint=None):
    f = QFrame(); f.setObjectName("card"); v = QVBoxLayout(f); v.setContentsMargins(22, 18, 22, 20); v.setSpacing(14)
    t = QLabel(title); t.setObjectName("h2"); v.addWidget(t)
    if hint: h = QLabel(hint); h.setObjectName("hint"); h.setWordWrap(True); v.addWidget(h)
    form = QFormLayout(); form.setHorizontalSpacing(24); form.setVerticalSpacing(14); form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow); v.addLayout(form)
    return f, form, v


def mk_page(title, *cards):
    sa = QScrollArea(); sa.setWidgetResizable(True); sa.setFrameShape(QFrame.Shape.NoFrame)
    sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    inner = QWidget(); v = QVBoxLayout(inner); v.setContentsMargins(8, 4, 12, 18); v.setSpacing(18)
    h = QLabel(title); h.setObjectName("h1"); v.addWidget(h)
    if title in PAGE_SUB: sub = QLabel(PAGE_SUB[title]); sub.setObjectName("sub"); v.addWidget(sub); v.addSpacing(6)
    for c in cards: v.addWidget(c)
    v.addStretch(); sa.setWidget(inner); sa.viewport().setAutoFillBackground(False); inner.setAutoFillBackground(False)
    return sa


class Switch(QCheckBox):
    """Modern on/off toggle that replaces the plain checkbox."""
    def __init__(s, text=""): super().__init__(text); s.setCursor(Qt.CursorShape.PointingHandCursor); s.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
    def sizeHint(s): return QSize(50 + (s.fontMetrics().horizontalAdvance(s.text()) + 12 if s.text() else 0), 28)
    def hitButton(s, pos): return s.rect().contains(pos)
    def enterEvent(s, e): s.update(); super().enterEvent(e)
    def leaveEvent(s, e): s.update(); super().leaveEvent(e)

    def paintEvent(s, e):
        p = QPainter(s); p.setRenderHint(QPainter.RenderHint.Antialiasing); on = s.isChecked(); h = s.height()
        track = QRectF(0, (h - 22) / 2, 42, 22)
        if on:
            g = QLinearGradient(track.topLeft(), track.topRight())
            g.setColorAt(0, QColor("#5b7cfa")); g.setColorAt(1, QColor("#8b6cff"))
            p.setBrush(g)
        else:
            p.setBrush(QColor("#3b4152" if s.underMouse() else "#323747"))
        p.setPen(Qt.PenStyle.NoPen); p.drawRoundedRect(track, 11, 11)
        knob = QRectF(22 if on else 2, (h - 18) / 2, 18, 18)
        p.setBrush(QColor(0, 0, 0, 40)); p.drawEllipse(knob.translated(0, 1))
        p.setBrush(QColor("#ffffff")); p.drawEllipse(knob)
        if s.text():
            p.setPen(QColor("#e7eaf3" if s.isEnabled() else "#5c6478")); p.setFont(s.font())
            p.drawText(QRectF(52, 0, s.width() - 52, h), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), s.text())


class SliderField(QWidget):
    """A slider with an inline value readout; keeps the same value()/setValue() API as a spin box."""
    valueChanged = pyqtSignal(float)

    def __init__(s, lo, hi, step=1, suffix="", scale=1, width=160):
        super().__init__()
        h = QHBoxLayout(s); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(12)
        s.scale = scale; s.suffix = suffix
        s.sl = QSlider(Qt.Orientation.Horizontal); s.sl.setRange(lo, hi); s.sl.setSingleStep(step); s.sl.setPageStep(max(step, (hi - lo) // 10))
        s.sl.setMinimumWidth(width); s.sl.setCursor(Qt.CursorShape.PointingHandCursor)
        s.val = QLabel(""); s.val.setObjectName("hint"); s.val.setMinimumWidth(62); s.val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        h.addWidget(s.sl, 1); h.addWidget(s.val)
        s.sl.valueChanged.connect(s._changed)
        s._changed(s.sl.value())

    def _changed(s, v):
        s.val.setText((f"{v / s.scale:.1f}" if s.scale != 1 else f"{v:,}") + s.suffix)
        s.valueChanged.emit(v / s.scale if s.scale != 1 else v)

    def value(s): return s.sl.value() / s.scale if s.scale != 1 else s.sl.value()

    def setValue(s, v):
        s.sl.blockSignals(True); s.sl.setValue(int(round(float(v) * s.scale))); s.sl.blockSignals(False)
        s._changed(s.sl.value())


def hint_label(text):
    l = QLabel(text); l.setObjectName("hint"); l.setWordWrap(True); return l


class SecretEdit(QWidget):
    """API-key field: hidden by default, Show/Hide toggle."""
    def __init__(s, placeholder="Paste API key"):
        super().__init__(); h = QHBoxLayout(s); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(6)
        s.e = QLineEdit(); s.e.setEchoMode(QLineEdit.EchoMode.Password); s.e.setPlaceholderText(placeholder)
        s.b = QPushButton("Show"); s.b.setCheckable(True); s.b.setFixedWidth(64); s.b.setAutoDefault(False)
        s.b.toggled.connect(lambda on: (s.e.setEchoMode(QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password), s.b.setText("Hide" if on else "Show")))
        h.addWidget(s.e, 1); h.addWidget(s.b)

    def text(s): return s.e.text().strip()
    def setText(s, t): s.e.setText(t or "")


class HotkeyEdit(QLineEdit):
    """Captures a shortcut with Qt key events (no global keyboard hook, so keys are never forwarded to other apps)."""
    captured = pyqtSignal(str)
    rec = False; _prev = ""   # class defaults: Qt calls event() during super().__init__(), before instance attributes exist
    K = Qt.Key
    NAMES = {K.Key_Space.value: "space", K.Key_Return.value: "enter", K.Key_Enter.value: "enter", K.Key_Tab.value: "tab",
             K.Key_Backspace.value: "backspace", K.Key_Delete.value: "delete", K.Key_Insert.value: "insert", K.Key_Home.value: "home",
             K.Key_End.value: "end", K.Key_PageUp.value: "page up", K.Key_PageDown.value: "page down", K.Key_Up.value: "up",
             K.Key_Down.value: "down", K.Key_Left.value: "left", K.Key_Right.value: "right"}
    MODS = {K.Key_Control.value, K.Key_Shift.value, K.Key_Alt.value, K.Key_Meta.value, K.Key_AltGr.value, K.Key_unknown.value}

    def __init__(s): super().__init__(); s.setReadOnly(True); s.rec = False; s._prev = ""

    def start(s): s.rec = True; s._prev = s.text(); s.setText("Press the shortcut…  (Esc cancels)"); s.setFocus()

    def _end(s, text, emit):
        s.rec = False; s.setText(text); s.captured.emit(emit)

    def event(s, e):
        if s.rec and e.type() == QEvent.Type.ShortcutOverride: e.accept(); return True
        if s.rec and e.type() == QEvent.Type.KeyPress: s.keyPressEvent(e); return True
        return super().event(e)

    def focusOutEvent(s, e):
        if s.rec: s._end(s._prev, "")
        super().focusOutEvent(e)

    def keyPressEvent(s, e):
        if not s.rec: return super().keyPressEvent(e)
        k = e.key()
        if k == Qt.Key.Key_Escape.value: s._end(s._prev, ""); return
        if k in s.MODS: return
        m, KM = e.modifiers(), Qt.KeyboardModifier; parts = []
        for flag, name in ((KM.ControlModifier, "ctrl"), (KM.AltModifier, "alt"), (KM.ShiftModifier, "shift"), (KM.MetaModifier, "windows")):
            if m & flag: parts.append(name)
        if k in s.NAMES: parts.append(s.NAMES[k])
        elif Qt.Key.Key_F1.value <= k <= Qt.Key.Key_F24.value: parts.append(f"f{k - Qt.Key.Key_F1.value + 1}")
        else:
            nm = QKeySequence(k).toString().lower()
            if not nm: return
            parts.append(nm)
        combo = "+".join(parts); s._end(combo, combo)


class ModelDownloadDialog(QDialog):
    """Pick one catalog model and download it with real progress, speed, cancellation and error handling."""
    progress = pyqtSignal(int, int, float)          # done bytes, total bytes, bytes/second
    dl_result = pyqtSignal(object, str)              # path or None, error text (not named `result`: QDialog has that method)

    def __init__(s, mgr, parent=None):
        super().__init__(parent); s.mgr = mgr; s.path = None; s._cancel = threading.Event(); s._busy = False
        s.setWindowTitle("Download a local model"); s.setMinimumWidth(620); s.setStyleSheet(SETTINGS_QSS)
        v = QVBoxLayout(s); v.setContentsMargins(22, 20, 22, 18); v.setSpacing(12)
        t = QLabel("Local models"); t.setObjectName("h1"); v.addWidget(t)
        v.addWidget(hint_label("Quantized GGUF models from Hugging Face, saved in the app's models folder. They run fully offline with llama.cpp. "
                               "Sizes are the real download sizes; a model needs roughly its size in RAM while it runs."))
        s.lst = QListWidget(); s.lst.setMinimumHeight(190)
        for m in CATALOG:
            installed = mgr.downloaded(m["id"])
            li = QListWidgetItem(f"{m['name']}  ·  {lm_size(m['bytes'])}" + ("  ·  installed" if installed else "") + f"\n{m['note']}")
            li.setData(Qt.ItemDataRole.UserRole, m["id"]); s.lst.addItem(li)
        s.lst.setCurrentRow(0); v.addWidget(s.lst, 1)
        s.bar = QProgressBar(); s.bar.setRange(0, 100); s.bar.setValue(0); s.bar.setTextVisible(False); s.bar.hide()
        s.plabel = hint_label(""); s.plabel.hide(); v.addWidget(s.bar); v.addWidget(s.plabel)
        row = QHBoxLayout(); s.go = QPushButton("Download"); s.go.setObjectName("save"); s.cancel = QPushButton("Cancel")
        s.close_btn = QPushButton("Close"); s.close_btn.setObjectName("ghost")
        row.addStretch(); row.addWidget(s.close_btn); row.addWidget(s.cancel); row.addWidget(s.go); v.addLayout(row)
        s.go.clicked.connect(s.start); s.cancel.clicked.connect(s.reject); s.close_btn.clicked.connect(s.reject)
        s.progress.connect(s._on_progress); s.dl_result.connect(s._on_result)
        s.cancel.hide()

    def start(s):
        if s._busy: return
        it = s.lst.currentItem()
        if it is None: return
        mid = it.data(Qt.ItemDataRole.UserRole)
        s._cancel.clear(); s._busy = True; s.path = None
        s.go.setEnabled(False); s.lst.setEnabled(False); s.cancel.show(); s.bar.setValue(0); s.bar.show(); s.plabel.show()
        s.plabel.setText("Starting the download…")

        def work():
            try:
                p = s.mgr.download(mid, on_progress=lambda d, t, sp: s.progress.emit(d, t, sp), cancelled=s._cancel.is_set)
                s.dl_result.emit(p, "")
            except ModelError as ex:
                s.dl_result.emit(None, str(ex))
            except Exception as ex:
                s.dl_result.emit(None, f"Unexpected error: {str(ex)[:160]}")
        threading.Thread(target=work, daemon=True).start()

    def _on_progress(s, done, total, speed):
        if total > 0: s.bar.setValue(min(100, int(done * 100 / total)))
        s.plabel.setText(f"{lm_size(done)} of {lm_size(total)}  ·  {lm_size(speed)}/s")

    def _on_result(s, path, err):
        s._busy = False; s.go.setEnabled(True); s.lst.setEnabled(True); s.cancel.hide()
        if path:
            s.path = path; s.bar.setValue(100); s.plabel.setText("Downloaded: " + os.path.basename(path))
            s.accept(); return
        s.bar.hide(); s.plabel.setText("⚠ " + err); s.plabel.show()

    def reject(s):
        if s._busy:
            s._cancel.set(); s.plabel.setText("Cancelling…"); return
        super().reject()


class OllamaSetupDialog(QDialog):
    """Install Ollama, start it and pull a small model - with live status, real progress, retry and cancel.

    This is the non-failing path that replaces the old “Ollama is not installed” error: the recovery steps run
    in a worker thread, every step is visible, a permission or network problem is explained with what to do
    next, and Retry reuses the installed pieces instead of starting over.
    """
    status = pyqtSignal(str)
    progress = pyqtSignal(int, int, str)
    done = pyqtSignal(bool, str)

    def __init__(s, app, parent=None, autostart=True, model=""):
        super().__init__(parent); s.app = app; s.mgr = app.ov.local
        s.ok = False; s.message = ""; s._busy = False; s._cancel = threading.Event()
        s.setWindowTitle("Set up Ollama"); s.setMinimumWidth(600); s.setStyleSheet(SETTINGS_QSS)
        v = QVBoxLayout(s); v.setContentsMargins(22, 20, 22, 18); v.setSpacing(10)
        t = QLabel("Local model · Ollama"); t.setObjectName("h1"); v.addWidget(t)
        v.addWidget(hint_label("Ollama runs models on this PC with no API key. If it is missing, the app downloads the "
                               "official installer, starts the service and pulls a small model - all from here. "
                               "Nothing is installed without this screen."))
        det = []
        try:
            if s.mgr.ollama_installed(): det.append("installed")
            if s.mgr.ollama_running(): det.append("running")
            tags = s.mgr.ollama_models()
            if tags: det.append("models: " + ", ".join(tags[:4]))
        except Exception:
            pass
        s.detected = hint_label("Detected: " + (" · ".join(det) if det else "not installed yet")); v.addWidget(s.detected)
        form = QFormLayout()
        s.model = QComboBox(); s.model.setEditable(True)
        seen = []
        for tag in [model, getattr(s.mgr, "ollama_model", lambda: "")(), "qwen2.5:0.5b", "qwen2.5:1.5b", "llama3.2:1b", "llama3.2:3b", "phi3:mini"]:
            tag = str(tag or "").strip()
            if tag and tag not in seen: seen.append(tag); s.model.addItem(tag)
        form.addRow("Model", s.model); v.addLayout(form)
        v.addWidget(hint_label("qwen2.5:0.5b is about 0.4 GB and fast on CPU. Any other Ollama tag also works."))
        s.state = hint_label("Ready to start."); s.state.setWordWrap(True); v.addWidget(s.state)
        s.bar = QProgressBar(); s.bar.setRange(0, 100); s.bar.setValue(0); s.bar.setTextVisible(False); s.bar.hide(); v.addWidget(s.bar)
        s.note = hint_label(""); s.note.setWordWrap(True); s.note.hide(); v.addWidget(s.note)
        row = QHBoxLayout(); s.close_btn = QPushButton("Close"); s.cancel = QPushButton("Cancel"); s.go = QPushButton("Install & start")
        s.go.setObjectName("save"); s.cancel.hide()
        row.addStretch(); row.addWidget(s.close_btn); row.addWidget(s.cancel); row.addWidget(s.go); v.addLayout(row)
        s.go.clicked.connect(s.start); s.cancel.clicked.connect(s.cancel_setup); s.close_btn.clicked.connect(s.reject)
        s.status.connect(s.state.setText); s.progress.connect(s._on_progress); s.done.connect(s._on_done)
        if autostart: QTimer.singleShot(150, s.start)

    def _on_progress(s, done, total, text):
        s.bar.show()
        if total > 0:
            s.bar.setRange(0, 100); s.bar.setValue(max(0, min(100, int(done * 100 / total))))
        else:
            s.bar.setRange(0, 0)                     # indeterminate: the step has no byte count
        if text: s.state.setText(text)

    def start(s):
        if s._busy: return
        model = s.model.currentText().strip()
        s._cancel.clear(); s._busy = True; s.ok = False; s.message = ""
        s.go.setEnabled(False); s.go.setText("Working…"); s.cancel.show(); s.close_btn.setEnabled(False)
        s.note.hide(); s.bar.show(); s.bar.setRange(0, 0); s.state.setText("Checking Ollama…")

        def work():
            try:
                ok, msg = s.mgr.ensure_ollama(model, on_status=lambda t: s.status.emit(str(t)),
                                              on_progress=lambda d, t, x: s.progress.emit(d, t, x),
                                              cancel=s._cancel.is_set, allow_install=True)
            except Exception as ex:                     # ensure_ollama normally never raises; be certain
                ok, msg = False, f"Unexpected error: {str(ex)[:180]}"
            s.done.emit(bool(ok), str(msg))
        threading.Thread(target=work, daemon=True, name="ollama-setup-dialog").start()

    def _on_done(s, ok, msg):
        s._busy = False; s.go.setEnabled(True); s.cancel.hide(); s.close_btn.setEnabled(True)
        if ok:
            s.ok = True; s.message = msg; s.bar.setRange(0, 100); s.bar.setValue(100)
            s.state.setText("✓ " + msg)
            c = s.app.cfg
            c["backend"] = "local"; c["local_runtime"] = "ollama"; c["setup_done"] = True
            # ensure_ollama() already stored the real tag; re-reading the (cold) probe here could
            # replace it with the default model, so the saved tag is left untouched.
            try: save_cfg(c)
            except Exception as ex: s.note.setText(f"Settings could not be written: {ex}"); s.note.show()
            try: s.app.ov.update_mode()
            except Exception: pass
            try: s.app.settings.models.load(); s.app.settings.models.refresh()
            except Exception: pass
            s.go.setText("Continue")
            try: s.go.clicked.disconnect()
            except Exception: pass
            s.go.clicked.connect(s.accept)
        else:
            s.bar.hide(); s.go.setText("Retry")
            s.state.setText("⚠ " + msg)
            s.note.setText("You can retry after fixing the problem above. If Ollama cannot be installed here, "
                           "install it from https://ollama.com/download and press Retry - your other settings are untouched.")
            s.note.show()

    def cancel_setup(s):
        s._cancel.set(); s.state.setText("Cancelling…"); s.cancel.setEnabled(False)

    def reject(s):
        if s._busy:
            s._cancel.set(); s.state.setText("Cancelling…"); return
        super().reject()


class SetupWizard(QDialog):
    """Startup / “Switch mode” screen: choose Local (offline) or External API, and set it up right here."""
    progress = pyqtSignal(int, int, float)
    dl_done = pyqtSignal(object, str)
    MODES = ["OpenRouter", "Gemini", "OpenAI", "Groq", "Custom"]

    def __init__(s, app, parent=None):
        super().__init__(parent); s.app = app; s.mgr = app.ov.local
        s.mode = "local"; s._cancel = threading.Event(); s._busy = False
        s.setWindowTitle("AI Overlay - choose your AI"); s.setMinimumSize(780, 600); s.setStyleSheet(SETTINGS_QSS)
        v = QVBoxLayout(s); v.setContentsMargins(26, 24, 26, 18); v.setSpacing(12)
        t = QLabel("Welcome to AI Overlay"); t.setObjectName("h1"); v.addWidget(t)
        v.addWidget(hint_label("Choose where answers come from. You can switch any time from the tray menu, the header chip or Settings > Models."))

        row = QHBoxLayout(); row.setSpacing(12); s.btns = {}
        for key, text in (("local", "💻  Local model\nPrivate & offline, runs on this PC"),
                          ("api", "☁  External API\nLatest cloud models, needs an API key")):
            b = QPushButton(text); b.setCheckable(True); b.setMinimumHeight(74); b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _, k=key: s.set_mode(k)); s.btns[key] = b; row.addWidget(b, 1)
        v.addLayout(row)

        s.stack = QStackedWidget(); v.addWidget(s.stack, 1)
        s.stack.addWidget(s._local_page()); s.stack.addWidget(s._api_page())
        s.msg = hint_label(""); v.addWidget(s.msg)
        bar = QHBoxLayout(); s.later = QPushButton("Later"); s.go = QPushButton("Continue"); s.go.setObjectName("save")
        bar.addStretch(); bar.addWidget(s.later); bar.addWidget(s.go); v.addLayout(bar)
        s.later.clicked.connect(s.reject); s.go.clicked.connect(s.accept)
        s.progress.connect(s._on_progress); s.dl_done.connect(s._on_dl_done)
        s.set_mode("local" if str(app.cfg.get("backend") or "") in ("local", "auto") else "api")
        s._fill_models(); s._ollama_line(); s._preset_changed()

    # ---------- mode ----------
    def set_mode(s, mode):
        s.mode = "api" if mode == "api" else "local"
        for key, b in s.btns.items():
            b.setChecked(key == s.mode); b.setObjectName("save" if key == s.mode else "")
            b.style().unpolish(b); b.style().polish(b)
        s.stack.setCurrentIndex(0 if s.mode == "local" else 1)
        s.msg.setText("")

    # ---------- local page ----------
    def _local_page(s):
        w = QWidget(); v = QVBoxLayout(w); v.setContentsMargins(0, 8, 0, 0); v.setSpacing(10)
        v.addWidget(QLabel("A small model that runs fully offline: download it once and no internet or key is needed."))
        s.models = QListWidget(); s.models.setMinimumHeight(160)
        for m in CATALOG:
            it = QListWidgetItem(""); it.setData(Qt.ItemDataRole.UserRole, m["id"]); s.models.addItem(it)
        s.models.setCurrentRow(0); v.addWidget(s.models, 1)
        s.bar = QProgressBar(); s.bar.setRange(0, 100); s.bar.setTextVisible(False); s.bar.hide(); v.addWidget(s.bar)
        s.dltxt = hint_label(""); s.dltxt.hide(); v.addWidget(s.dltxt)
        r = QHBoxLayout(); s.dl = QPushButton("Download selected model"); s.dl.setObjectName("save")
        s.folder = QPushButton("Open models folder")
        r.addWidget(s.dl); r.addWidget(s.folder); r.addStretch(); v.addLayout(r)
        s.dl.clicked.connect(s.download); s.folder.clicked.connect(s.open_folder)
        r2 = QHBoxLayout(); s.ollama = QPushButton("Set up Ollama automatically…")
        s.ollama.setToolTip("No model file to download? Install Ollama, start it and pull a small model from here.")
        s.ollama.clicked.connect(s.setup_ollama); r2.addWidget(s.ollama); r2.addStretch(); v.addLayout(r2)
        s.olstat = hint_label(""); s.olstat.setWordWrap(True); v.addWidget(s.olstat)
        v.addWidget(hint_label(f"A model needs roughly its download size in RAM while it runs. Saved in {s.mgr.dir}"))
        return w

    def setup_ollama(s):
        d = OllamaSetupDialog(s.app, s, autostart=True)
        d.exec()
        try: s.mgr.invalidate_probe()
        except Exception: pass
        s._fill_models()
        if d.ok:
            s.msg.setText("Ollama is ready - press Continue to use it offline.")

    def _ollama_line(s):
        try:
            tags = s.mgr.ollama_models()
            if tags: s.olstat.setText("Ollama is running with " + ", ".join(tags[:3]) + " - press Continue to use it.")
            elif s.mgr.ollama_installed(): s.olstat.setText("Ollama is installed but not running. Use “Set up Ollama automatically” to start it.")
            else: s.olstat.setText("Ollama is not installed. “Set up Ollama automatically” installs it, starts it and pulls a model.")
        except Exception:
            s.olstat.setText("")

    def _fill_models(s):
        for i in range(s.models.count()):
            it = s.models.item(i); m = CATALOG_BY_ID.get(it.data(Qt.ItemDataRole.UserRole))
            if not m: continue
            installed = s.mgr.downloaded(m["id"])
            it.setText(f"{m['name']}  ·  {lm_size(m['bytes'])} download" + ("   ✔ installed" if installed else "") + f"\n{m['note']}")

    def _selected_id(s):
        it = s.models.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it is not None else ""

    def download(s):
        if s._busy: return
        mid = s._selected_id()
        if not mid: return
        if s.mgr.downloaded(mid): s.msg.setText("That model is already installed - press Continue."); return
        s._cancel.clear(); s._busy = True; s.dl.setEnabled(False); s.bar.setValue(0); s.bar.show(); s.dltxt.show()
        s.dltxt.setText("Starting the download…"); s.msg.setText("")

        def work():
            try:
                p = s.mgr.download(mid, on_progress=lambda d, t, sp: s.progress.emit(d, t, sp), cancelled=s._cancel.is_set)
                s.dl_done.emit(p, "")
            except ModelError as ex:
                s.dl_done.emit(None, str(ex))
            except Exception as ex:
                s.dl_done.emit(None, f"Unexpected error: {str(ex)[:160]}")
        threading.Thread(target=work, daemon=True).start()

    def _on_progress(s, done, total, speed):
        if total > 0: s.bar.setValue(min(100, int(done * 100 / total)))
        s.dltxt.setText(f"{lm_size(done)}" + (f" of {lm_size(total)}" if total else "") + f"  ·  {lm_size(speed)}/s")

    def _on_dl_done(s, path, err):
        s._busy = False; s.dl.setEnabled(True)
        if path:
            s.bar.setValue(100); s.dltxt.setText("Downloaded " + os.path.basename(path)); s._fill_models()
            try: save_cfg(s.app.cfg)
            except Exception: pass
            s.msg.setText("Model ready. Press Continue to use it offline.")
        else:
            s.bar.hide(); s.dltxt.setText("⚠ " + err)

    def open_folder(s):
        try: s.mgr.ensure_dir(); os.startfile(s.mgr.dir)
        except Exception:
            try: subprocess.Popen(["explorer", s.mgr.dir], creationflags=NO_WINDOW)
            except Exception: pass

    # ---------- API page ----------
    def _api_page(s):
        w = QWidget(); v = QVBoxLayout(w); v.setContentsMargins(0, 8, 0, 0); v.setSpacing(10)
        v.addWidget(QLabel("Any OpenAI-compatible endpoint works. The key is stored only in config.json next to the app."))
        form = QFormLayout(); form.setHorizontalSpacing(18); form.setVerticalSpacing(12)
        s.preset = QComboBox(); s.preset.addItems(s.MODES)
        s.key = SecretEdit("Paste your API key")
        s.url = QLineEdit(); s.model = QLineEdit()
        form.addRow("Provider", s.preset); form.addRow("API key", s.key)
        form.addRow("Endpoint URL", s.url); form.addRow("Model", s.model); v.addLayout(form)
        v.addWidget(hint_label("OpenRouter, Gemini, OpenAI and Groq have their endpoint and model filled in already. Choose Custom for LM Studio, "
                               "Ollama or any other server; leave the key empty for a local server."))
        s.preset.currentIndexChanged.connect(s._preset_changed)
        v.addStretch()
        return w

    def _preset_changed(s, *_):
        name = s.preset.currentText(); d = PRESETS.get(name) or {}
        s.url.setText(d.get("url", "")); s.model.setText(d.get("model", ""))
        prov = next((p for p in (s.app.cfg.get("providers") or []) if p.get("name") == name and not p.get("local")), None)
        s.key.setText(prov.get("key", "") if prov else "")

    # ---------- finish ----------
    def accept(s):
        c = s.app.cfg
        if s.mode == "local":
            mid = s._selected_id(); path = s.mgr.downloaded(mid) if mid else None
            if not path:
                models = s.mgr.list_models()
                path = models[0]["path"] if models else None
            ollama_tags = []
            try: ollama_tags = s.mgr.ollama_models()
            except Exception: pass
            if not path and ollama_tags:
                # Ollama is the local runtime here: no GGUF file is needed at all.
                c["backend"] = "local"; c["local_runtime"] = "ollama"
                c["local_ollama_model"] = s.mgr.ollama_model()
                c["setup_done"] = True
                try: save_cfg(c)
                except Exception as ex: s.msg.setText(f"Couldn't write config.json: {ex}"); return
                super().accept(); return
            if not path:
                s.msg.setText("Download a model, or press “Set up Ollama automatically” (or choose External API)."); return
            c["backend"] = "local"; c["local_model"] = os.path.basename(path)
            c["local_runtime"] = "llama" if s.mgr.llama_binary() else "auto"
        else:
            name = s.preset.currentText(); url = s.url.text().strip(); model = s.model.text().strip(); key = s.key.text()
            if not url: s.msg.setText("Enter the API endpoint URL for this provider."); return
            if not model: s.msg.setText("Enter the model name to request."); return
            if not key and "localhost" not in url and "127.0.0.1" not in url:
                s.msg.setText("Enter your API key for " + name + "."); return
            provs = list(c.get("providers") or [])
            existing = next((p for p in provs if p.get("name") == name and not p.get("local")), None)
            if existing is None:
                provs.append(make_provider(name if name in PRESETS else "Custom", name=name, url=url, model=model,
                                           key=key, vision=bool((PRESETS.get(name) or {}).get("vision"))))
            else:
                existing.update(url=url, model=model)
                if key: existing["key"] = key
            c["providers"] = provs; c["backend"] = "api"
        c["setup_done"] = True
        try: save_cfg(c)
        except Exception as ex: s.msg.setText(f"Couldn't write config.json: {ex}"); return
        super().accept()

    def reject(s):
        if s._busy: s._cancel.set(); s.dltxt.setText("Cancelling…"); return
        super().reject()


class ModelPanel(QObject):
    """Settings > Models: the inference toggle, the GGUF downloader / storage manager and the local runtime."""
    status = pyqtSignal(str)

    def __init__(s, app):
        super().__init__(); s.app = app; s.mgr = app.ov.local; s.cards = []; s._busy = False
        c1, f1, v1 = mk_card("Inference backend", "Choose where answers come from. File scanning and tool actions (WhatsApp) run locally in both modes, so the rest of the app behaves the same.")
        s.backend = QComboBox(); s.backend.addItem("External API (the providers list)", "api")
        s.backend.addItem("Local model (offline on this PC)", "local")
        s.backend.addItem("Auto (local when running, API otherwise)", "auto")
        s.runtime = QComboBox()
        for key, label in RUNTIME_LABELS: s.runtime.addItem(label, key)
        s.backend_hint = hint_label(""); s.backend_hint.setWordWrap(True)
        f1.addRow("Answers come from", s.backend); f1.addRow("Local runtime", s.runtime); v1.addWidget(s.backend_hint)
        row0 = QHBoxLayout(); s.setup = QPushButton("Switch AI mode…"); s.setup.clicked.connect(s.switch_mode)
        row0.addWidget(s.setup); row0.addStretch(); v1.addLayout(row0)
        s.ollama_btn = QPushButton("Set up Ollama automatically…")
        s.ollama_btn.setToolTip("Install Ollama if needed, start it, and pull a small model - with progress and retry.")
        s.ollama_btn.clicked.connect(lambda: s.setup_ollama(auto=True))
        s.backend.currentIndexChanged.connect(s.apply); s.runtime.currentIndexChanged.connect(s.apply)
        s.cards.append(c1)

        c2, f2, v2 = mk_card("Local models", "Download a small GGUF model here and it is ready to use offline. Downloads can be cancelled and resumed; "
                                              "they go straight into the models folder next to the app.")
        s.lst = QListWidget(); s.lst.setMinimumHeight(160)
        s.lst.itemSelectionChanged.connect(s.use_selected)
        v2.addWidget(s.lst, 1)
        s.used = hint_label(""); v2.addWidget(s.used)
        row = QHBoxLayout()
        for label, fn in (("Download model…", s.open_download), ("Download from URL…", s.download_url), ("Use selected", s.use_selected),
                          ("Delete", s.delete), ("Refresh", s.refresh), ("Open folder", s.open_folder)):
            b = QPushButton(label); b.clicked.connect(fn); row.addWidget(b)
        row.addStretch(); v2.addLayout(row)
        s.cards.append(c2)

        c3, f3, v3 = mk_card("Local runtime", "llama.cpp runs the downloaded GGUF on 127.0.0.1; Ollama is used automatically when it is already running. "
                                              "Put llama-server.exe in a “llama” folder next to the app if it is not installed on your PATH.")
        s.run_state = hint_label(""); f3.addRow("Status", s.run_state)
        row = QHBoxLayout(); s.start = QPushButton("Start local server"); s.stop = QPushButton("Stop")
        s.start.clicked.connect(s.start_server); s.stop.clicked.connect(s.stop_server)
        row.addWidget(s.start); row.addWidget(s.stop); row.addWidget(s.ollama_btn); row.addStretch()
        v3.addLayout(row)
        v3.addWidget(hint_label(f"Models folder: {s.mgr.dir}"))
        s.cards.append(c3)
        s.status.connect(lambda t: s.run_state.setText(t))
        s.timer = QTimer(s); s.timer.timeout.connect(s.poll_status); s.timer.start(2500)
        s.refresh()

    # ---------- persistence ----------
    def load(s):
        c = s.app.cfg
        s.backend.blockSignals(True); s.runtime.blockSignals(True)
        s.backend.setCurrentIndex(max(0, s.backend.findData(c.get("backend", "api"))))
        s.runtime.setCurrentIndex(max(0, s.runtime.findData(c.get("local_runtime", "auto"))))
        s.backend.blockSignals(False); s.runtime.blockSignals(False)
        s.refresh(); s.poll_status()

    def apply(s, *_):
        c = s.app.cfg
        c["backend"] = s.backend.currentData() or "api"
        c["local_runtime"] = s.runtime.currentData() or "auto"
        try: save_cfg(c)
        except Exception: pass
        s._hint()
        try: s.app.ov.update_mode()
        except Exception: pass
        # Choosing Local (or Auto) with nothing to run used to leave the app quietly on the API. Bring the
        # selected runtime up instead, and open the guided install when a piece is missing.
        mode = c["backend"]
        if mode in ("local", "auto") and not getattr(s, "_ollama_prompted", False):
            ready = bool(s.mgr.provider())
            if not ready:
                s.mgr.ensure_provider_async()
                has_gguf = bool(s.mgr.selected_path())
                has_ollama = bool(s.mgr.ollama_models())
                if not has_gguf and not has_ollama and c["local_runtime"] in ("auto", "ollama"):
                    s._ollama_prompted = True
                    QTimer.singleShot(80, lambda: s.setup_ollama(auto=True))

    def switch_mode(s):
        if not s.app.show_setup(): return
        s.load(); s.refresh(); s.status.emit("Mode switched.")

    def _hint(s):
        mode = str(s.app.cfg.get("backend"))
        s.runtime.setEnabled(mode in ("local", "auto"))
        if mode == "api":
            s.backend_hint.setText("Using the configured API providers, tried top to bottom in Settings > Providers.")
        elif mode == "auto" and (s.mgr.selected_path() or s.mgr.ollama_models()):
            s.backend_hint.setText("Auto mode: the local model answers when it is running; otherwise the API providers take over. "
                                   "Nothing is started in the background unless a request arrives.")
        elif mode == "auto" and s.mgr.ollama_installed():
            s.backend_hint.setText("Auto mode: Ollama is installed but not running. “Set up Ollama automatically” starts it and pulls a model.")
        elif mode == "auto":
            s.backend_hint.setText("Auto mode: no local model yet, so requests use the API providers. Download a GGUF below, or set up "
                                   "Ollama automatically, to enable local answers.")
        elif s.mgr.selected_path() or s.mgr.ollama_models():
            s.backend_hint.setText("Local mode: requests go to the local model first; the API list stays as a fallback when it is not running.")
        else:
            s.backend_hint.setText("Local mode needs a model: download one below, or press “Set up Ollama automatically” to install, "
                                   "start and pull one in one step.")

    # ---------- models ----------
    def refresh(s):
        s.mgr.refresh_async()
        models = s.mgr.list_models(); cur = str(s.app.cfg.get("local_model") or "")
        s.lst.blockSignals(True); s.lst.clear()
        for m in models:
            li = QListWidgetItem(f"{m['label']}  ·  {lm_size(m['size'])}" + ("   ✔ in use" if m["file"] == cur else "") + f"\n{m['file']}")
            li.setData(Qt.ItemDataRole.UserRole, m["file"]); s.lst.addItem(li)
            if m["file"] == cur: li.setSelected(True)
        if not models:
            li = QListWidgetItem("No local models yet - press “Download model…” to get one.")
            li.setFlags(Qt.ItemFlag.NoItemFlags); s.lst.addItem(li)
        s.lst.blockSignals(False)
        s.used.setText(f"{len(models)} model(s) · {lm_size(s.mgr.used_bytes())} used · {lm_size(s.mgr.free_bytes())} free on this drive")
        s._hint(); s.poll_status()

    def _pick(s):
        it = s.lst.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it is not None and (it.flags() & Qt.ItemFlag.ItemIsEnabled) else ""

    def use_selected(s):
        f = s._pick()
        if not f or f == s.app.cfg.get("local_model"): return
        s.app.cfg["local_model"] = f
        try: save_cfg(s.app.cfg)
        except Exception: pass
        if s.mgr.server_running(): s.mgr.stop_server()
        s.refresh()

    def open_download(s):
        d = ModelDownloadDialog(s.mgr, s.app.settings)
        if d.exec() and d.path:
            s.app.cfg["local_model"] = os.path.basename(d.path)
            try: save_cfg(s.app.cfg)
            except Exception: pass
            s.refresh()
            s.run_state.setText("Downloaded. Press “Start local server” to use it offline.")

    def download_url(s):
        """A GGUF from any http(s) URL - a Hugging Face repo file, a mirror or a private build."""
        url, ok = QInputDialog.getText(s.app.settings, "Custom local model", "GGUF download URL (https://…):")
        if not ok or not str(url).strip(): return
        s._busy = True; s.status.emit("Starting the download…")

        def work():
            try:
                p = s.mgr.download_custom(str(url).strip(), on_progress=lambda d, t, sp: s.status.emit(
                    f"Downloading… {lm_size(d)}" + (f" of {lm_size(t)}" if t else "") + f"  ·  {lm_size(sp)}/s"))
                s.status.emit("Downloaded " + os.path.basename(p) + " - press “Start local server” to use it offline.")
                s.app.ov.gui_sig.emit(s._after_custom)
            except ModelError as ex:
                s.status.emit("⚠ " + str(ex))
            except Exception as ex:
                s.status.emit("⚠ " + str(ex)[:160])
            finally:
                s._busy = False
        threading.Thread(target=work, daemon=True).start()

    def _after_custom(s):
        try: save_cfg(s.app.cfg)
        except Exception: pass
        s.refresh()
        try: s.app.ov.update_mode()
        except Exception: pass

    def delete(s):
        f = s._pick()
        if not f: return
        if QMessageBox.question(s.app.settings, "Delete model", f"Delete {f} from this computer? It can be downloaded again.") != QMessageBox.StandardButton.Yes: return
        try: s.mgr.delete(f)
        except ModelError as ex: QMessageBox.warning(s.app.settings, "Delete model", str(ex))
        try: save_cfg(s.app.cfg)
        except Exception: pass
        s.refresh()

    def open_folder(s):
        try:
            s.mgr.ensure_dir(); os.startfile(s.mgr.dir)
        except Exception:
            try: subprocess.Popen(["explorer", s.mgr.dir], creationflags=NO_WINDOW)
            except Exception: pass

    def poll_status(s):
        win = getattr(s.app, "settings", None)          # Settings is still being constructed on the first call
        if win is not None and not win.isVisible(): return
        state, detail = s.mgr.status()                 # cached probe: this timer never touches a socket
        s.mgr.refresh_async()                          # keep the cache warm off the GUI thread
        s.run_state.setText({"running": "● " + detail, "ollama": "● " + detail}.get(state, detail))
        s.start.setEnabled(state in ("stopped", "no-model", "ollama-stopped", "ollama-missing") and not s._busy)
        s.stop.setEnabled(s.mgr.server_running())

    def setup_ollama(s, auto=False):
        """The install/start/pull flow, reachable from the runtime card and automatically when Local is chosen."""
        dlg = getattr(s, "_ol_dlg", None)
        if dlg is not None and dlg.isVisible():
            dlg.raise_(); dlg.activateWindow(); return
        s._ol_dlg = OllamaSetupDialog(s.app, s.app.settings, autostart=auto)
        s._ol_dlg.finished.connect(lambda _=0: (s.load(), s.refresh()))
        s._ol_dlg.show(); s._ol_dlg.raise_(); s._ol_dlg.activateWindow()

    def start_server(s):
        s._busy = True; s.run_state.setText("Starting the local runtime…"); s.start.setEnabled(False)

        def work():
            try:
                rt = str(s.app.cfg.get("local_runtime") or "auto")
                if rt in ("ollama",) or (rt == "auto" and not s.mgr.llama_binary()):
                    ok, msg = s.mgr.ensure_ollama(allow_install=True)
                    s.status.emit(("● " if ok else "⚠ ") + msg)
                else:
                    s.status.emit("● llama.cpp is ready on " + s.mgr.start_server())
            except ModelError as ex: s.status.emit("⚠ " + str(ex))
            except Exception as ex: s.status.emit("⚠ " + str(ex)[:160])
            s._busy = False
        threading.Thread(target=work, daemon=True).start()

    def stop_server(s):
        s.mgr.stop_server(); s.status.emit("Local server stopped."); s.poll_status()


class MessagingPanel(QObject):
    """Settings > Messaging: the WhatsApp action tool, its transport and the local contact book."""
    tested = pyqtSignal(str)

    def __init__(s, app):
        super().__init__(); s.app = app; s.tool = whatsapp_tool(BASE); s.cards = []
        c1, f1, v1 = mk_card("WhatsApp action", "Lets the assistant send a message on command (“send a WhatsApp message saying Hi to Dana”). "
                                                  "Contacts are matched by name, alias or number; several matches or a missing number stop the send and ask you.")
        s.enabled = Switch("Allow the assistant to send WhatsApp messages")
        s.transport = QComboBox()
        for key, label in BACKEND_LABELS: s.transport.addItem(label, key)
        s.webhook = QLineEdit(); s.webhook.setPlaceholderText("http://127.0.0.1:3000/send")
        s.save_secret = SecretEdit("Optional shared secret (sent as X-Webhook-Secret)")
        s.token = SecretEdit("Meta Cloud API access token")
        s.pid = QLineEdit(); s.pid.setPlaceholderText("Phone number ID from the Meta app")
        s.cc = QLineEdit(); s.cc.setPlaceholderText("e.g. 972")
        f1.addRow("", s.enabled); f1.addRow("Transport", s.transport)
        f1.addRow("Webhook URL", s.webhook); f1.addRow("Webhook secret", s.save_secret)
        f1.addRow("Cloud API token", s.token); f1.addRow("Phone number ID", s.pid)
        f1.addRow("Default country code", s.cc)
        v1.addWidget(hint_label("Dry run (the default) sends nothing and writes each message to whatsapp_outbox.jsonl, so you can test the flow safely. "
                                "A webhook bridge is the usual way to use your own WhatsApp Web session."))
        s.cards.append(c1)

        c2, f2, v2 = mk_card("Contacts", "Saved locally in whatsapp_contacts.json. The assistant never needs your phone book: only these names and numbers.")
        s.contacts = QListWidget(); s.contacts.setMinimumHeight(150); v2.addWidget(s.contacts, 1)
        row = QHBoxLayout(); s.cname = QLineEdit(); s.cname.setPlaceholderText("Name")
        s.cphone = QLineEdit(); s.cphone.setPlaceholderText("Phone (+972…)")
        s.addb = QPushButton("Add"); s.addb.setObjectName("save"); s.delb = QPushButton("Remove")
        s.imp = QPushButton("Import CSV…")
        row.addWidget(s.cname, 1); row.addWidget(s.cphone, 1); row.addWidget(s.addb); row.addWidget(s.delb); row.addWidget(s.imp); v2.addLayout(row)
        v2.addWidget(hint_label("CSV format: name, phone[, alias…] — one contact per line. Double-click a contact to send it a test message."))
        s.addb.clicked.connect(s.add_contact); s.cphone.returnPressed.connect(s.add_contact)
        s.delb.clicked.connect(s.remove_contact); s.imp.clicked.connect(s.import_csv)
        s.contacts.itemDoubleClicked.connect(lambda it: (s.test_to.setText(it.text().split("  ·  ")[0]), s.test_to.setFocus()))
        s.cards.append(c2)

        c3, f3, v3 = mk_card("Send a test", "Runs the real tool with the transport above and reports exactly what happened (including a dry run).")
        s.test_to = QLineEdit(); s.test_to.setPlaceholderText("Contact name or phone")
        s.test_msg = QLineEdit(); s.test_msg.setPlaceholderText("Test message"); s.test_msg.setText("Test from AI Overlay")
        s.testb = QPushButton("Send test"); s.tr = hint_label(""); s.tr.setWordWrap(True)
        f3.addRow("To", s.test_to); f3.addRow("Message", s.test_msg); f3.addRow("", s.testb); v3.addWidget(s.tr)
        s.testb.clicked.connect(s.test_send)
        s.cards.append(c3)

    def load(s):
        wa = (s.app.cfg.get("whatsapp") or {})
        s.enabled.setChecked(bool(wa.get("enabled", True)))
        s.transport.setCurrentIndex(max(0, s.transport.findData(wa.get("backend", "dry_run"))))
        s.webhook.setText(wa.get("webhook_url", "")); s.save_secret.setText(wa.get("webhook_secret", ""))
        s.token.setText(wa.get("token", "")); s.pid.setText(wa.get("phone_number_id", "")); s.cc.setText(wa.get("default_country_code", ""))
        s.refresh_contacts()

    def collect(s, cfg=None):
        cfg = cfg if cfg is not None else s.app.cfg
        wa = dict(cfg.get("whatsapp") or {})
        wa.update(enabled=s.enabled.isChecked(), backend=s.transport.currentData() or "dry_run",
                  webhook_url=s.webhook.text().strip(), webhook_secret=s.save_secret.text(),
                  token=s.token.text(), phone_number_id=s.pid.text().strip(), default_country_code=s.cc.text().strip())
        cfg["whatsapp"] = wa
        normalize_backend(cfg)
        return cfg

    def refresh_contacts(s):
        s.contacts.clear()
        contacts = s.tool.load_contacts()
        for c in contacts: s.contacts.addItem(f"{c['name']}  ·  {c.get('phone') or 'no number'}")
        if not contacts: s.contacts.addItem("No contacts yet - add one above.")

    def add_contact(s):
        ok, msg = s.tool.add_contact(s.cname.text(), s.cphone.text())
        if not ok: QMessageBox.warning(s.app.settings, "WhatsApp", msg); return
        s.cname.clear(); s.cphone.clear(); s.refresh_contacts()

    def remove_contact(s):
        it = s.contacts.currentItem()
        if it is None or "  ·  " not in it.text(): return
        name = it.text().split("  ·  ")[0]
        if QMessageBox.question(s.app.settings, "Remove contact", f"Remove {name} from the WhatsApp contacts?") != QMessageBox.StandardButton.Yes: return
        s.tool.remove_contact(name); s.refresh_contacts()

    def import_csv(s):
        path, _ = QFileDialog.getOpenFileName(s.app.settings, "Import contacts", "", "CSV (*.csv);;All files (*)")
        if not path: return
        ok, msg = s.tool.import_csv(path)
        s.refresh_contacts(); (QMessageBox.information if ok else QMessageBox.warning)(s.app.settings, "WhatsApp contacts", msg)

    def test_send(s):
        s.collect(s.app.cfg)
        who, msg = s.test_to.text().strip(), s.test_msg.text().strip() or "Test message from AI Overlay"
        if not who: s.tr.setText("Enter a contact name or a phone number first."); return
        s.tr.setText("Sending…"); s.testb.setEnabled(False)

        def work():
            try: r = s.tool.execute({"do": "whatsapp", "to": who, "message": msg}, s.app.cfg)
            except Exception as ex: r = None
            text = (r.message + ("  " + r.needs_input if r.needs_input else "")) if r is not None else f"Unexpected error: {ex}"
            s.tested.emit(text)
        threading.Thread(target=work, daemon=True).start()

    def on_tested(s, text):
        s.tr.setText(text); s.testb.setEnabled(True)


class Settings(QDialog):
    PAGES = ["General", "Providers", "Models", "API keys", "Voice", "Display", "Orb", "Memory", "Connections", "Messaging", "Data"]
    ICONS = {"General": "⚙", "Providers": "🧠", "Models": "💻", "API keys": "🔑", "Voice": "🎙", "Display": "🖥", "Orb": "🔮", "Memory": "💾", "Connections": "🔗", "Messaging": "💬", "Data": "📦"}

    def __init__(s, app):
        super().__init__(); s.app = app; s.recording = None; s.provs = []; s.krows = []; s._ids = []
        s.models = ModelPanel(app); s.messaging = MessagingPanel(app); s.messaging.tested.connect(s.messaging.on_tested)
        s.setWindowTitle("AI Overlay - Settings"); s.setMinimumSize(920, 620); s.resize(1020, 700); s.setStyleSheet(SETTINGS_QSS)
        root = QVBoxLayout(s); root.setContentsMargins(22, 22, 22, 16); root.setSpacing(14)
        body = QHBoxLayout(); body.setSpacing(22); root.addLayout(body, 1)
        side = QFrame(); side.setObjectName("side"); side.setFixedWidth(228); sv = QVBoxLayout(side); sv.setContentsMargins(14, 22, 14, 14); sv.setSpacing(5)
        brand = QLabel("AI Overlay"); brand.setObjectName("brand"); ver = QLabel(f"Settings  ·  v{APP_VERSION}"); ver.setObjectName("ver")
        sv.addWidget(brand); sv.addWidget(ver); sv.addSpacing(12)
        s.nav = QListWidget(); s.nav.setObjectName("nav"); s.nav.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        for name in s.PAGES: s.nav.addItem(f"{s.ICONS[name]}   {name}")
        sv.addWidget(s.nav, 1); body.addWidget(side)
        s.stack = QStackedWidget(); body.addWidget(s.stack, 1)
        for build in (s._general, s._providers, s._models, s._apikeys, s._voice, s._display, s._orb, s._memory, s._connections, s._messaging, s._data): s.stack.addWidget(build())
        s.nav.currentRowChanged.connect(s.stack.setCurrentIndex); s.nav.setCurrentRow(0)

        sep = QFrame(); sep.setObjectName("sep"); sep.setFixedHeight(1); root.addWidget(sep)
        bar = QHBoxLayout(); bar.setContentsMargins(6, 4, 6, 0); bar.setSpacing(10); s.status = QLabel(""); s.status.setObjectName("hint")
        cancel = QPushButton("Cancel"); save = QPushButton("Save changes"); save.setObjectName("save"); cancel.setObjectName("ghost")
        cancel.clicked.connect(s.close); save.clicked.connect(s.save)
        bar.addWidget(s.status, 1); bar.addWidget(cancel); bar.addWidget(save); root.addLayout(bar)
        for b in s.findChildren(QPushButton): b.setAutoDefault(False); b.setDefault(False)    # Enter in a field must never press a random button
        for k, _ in HK_LABELS: s.edits[k].captured.connect(lambda combo, k=k: s.on_captured(k, combo))

    # ---------- pages ----------
    def _general(s):
        c1, f1, _ = mk_card("Assistant behavior")
        s.effort = QComboBox(); s.effort.addItems(["minimal", "low", "medium", "high"])
        s.sil = SliderField(4, 50, 1, " s", scale=10, width=150)          # 0.4 - 5.0 s
        s.steps = QSpinBox(); s.steps.setRange(1, 25)
        s.maxtok = SliderField(100, 4000, 50, " tokens", width=170)
        s.confirm = Switch("Ask before every mouse / keyboard / close-app action")
        f1.addRow("Thinking effort", s.effort); f1.addRow("Auto-send after silence", s.sil); f1.addRow("Max reply tokens", s.maxtok)
        f1.addRow("Max steps (Screen control)", s.steps); f1.addRow("", s.confirm)
        cm, fm, _ = mk_card("Music", "Free Spotify works: the assistant clicks Play for you and checks that music is really playing. YouTube starts by itself.")
        s.music = QComboBox(); s.music.addItems(["spotify", "youtube"]); fm.addRow("Play music with", s.music)
        s.sp_id = QLineEdit(); s.sp_id.setPlaceholderText("Optional, Premium accounts only"); fm.addRow("Spotify Client ID", s.sp_id)
        c2, f2, v2 = mk_card("Hotkeys", "Click Change, then press the new shortcut. Use a modifier (Ctrl / Alt / Shift / Win) or an F-key.")
        s.edits, s.btns = {}, {}
        for k, label in HK_LABELS:
            row = QHBoxLayout(); e = HotkeyEdit(); b = QPushButton("Change"); b.setFixedWidth(84)
            b.clicked.connect(lambda _, k=k: s.record(k)); row.addWidget(e, 1); row.addWidget(b); s.edits[k], s.btns[k] = e, b; f2.addRow(label, row)
        rb = QPushButton("Reset to defaults"); rb.clicked.connect(s.reset_hk); v2.addWidget(rb, 0, Qt.AlignmentFlag.AlignLeft)
        return mk_page("General", c1, cm, c2)

    def _providers(s):
        c, f, v = mk_card("Model providers", "Tried top to bottom; the first that answers wins. Any OpenAI-compatible endpoint works. API keys are managed in the “API keys” tab.")
        s.plist = QListWidget(); s.plist.setMinimumHeight(220); v.addWidget(s.plist, 1)
        row = QHBoxLayout()
        for txt, fn in (("Add", s.p_add), ("Edit", s.p_edit), ("Remove", s.p_del), ("↑", lambda: s.p_move(-1)), ("↓", lambda: s.p_move(1))):
            b = QPushButton(txt); b.clicked.connect(fn); row.addWidget(b)
        row.addStretch(); v.addLayout(row); s.plist.itemDoubleClicked.connect(lambda _: s.p_edit())
        c2, f2, v2 = mk_card("Usage today", "Requests, errors and exact tokens are tracked separately for every configuration (resets daily; Gemini at midnight Pacific). "
                                            "“Left” uses that configuration's daily limit - Groq reports the real number itself. The list is tried strictly top to bottom; a failure falls through to the next entry.")
        s.usage_lbl = QLabel(""); s.usage_lbl.setWordWrap(True); v2.addWidget(s.usage_lbl)
        rb = QPushButton("Reset counters"); rb.clicked.connect(lambda: (s.app.ov.usage.reset(), s.p_usage())); v2.addWidget(rb, 0, Qt.AlignmentFlag.AlignLeft)
        s.utimer = QTimer(s); s.utimer.timeout.connect(lambda: s.isVisible() and s.p_usage()); s.utimer.start(2000)
        return mk_page("Providers", c, c2)

    def _models(s):
        return mk_page("Models", *s.models.cards)

    def _messaging(s):
        return mk_page("Messaging", *s.messaging.cards)

    def _apikeys(s):
        c1, s.kform, _ = mk_card("Model providers", "One key per provider. Leave empty for local servers (Ollama, LM Studio).")
        c2, f2, _ = mk_card("Voice & speech", "Text-to-speech key (ElevenLabs or an OpenAI-compatible TTS) and the optional Whisper-style speech-to-text key.")
        s.tkey = SecretEdit("TTS API key (ElevenLabs / OpenAI)"); s.skey = SecretEdit("STT API key (e.g. Groq)")
        f2.addRow("TTS API key", s.tkey); f2.addRow("STT API key", s.skey)
        c3, f3, v3 = mk_card("Where keys are stored")
        v3.addWidget(hint_label("Keys are saved as plain text in config.json next to the program. Don't share or commit that file. "
                                "If a TTS key is empty, the ELEVENLABS_API_KEY environment variable is used."))
        return mk_page("API keys", c1, c2, c3)

    def _voice(s):
        c1, f1, v1 = mk_card("Voice", "Works out of the box with your computer's built-in voice: no account, no key. Pick how it sounds and how it talks.")
        s.speak_on = Switch("Speak replies aloud"); s.spk_notices = Switch("Read new notifications aloud while the overlay is open")
        s.vstyle = QComboBox(); s.persona = QComboBox()
        for k, st in VOICE_STYLES.items(): s.vstyle.addItem(f"{st['label']} - {st['desc']}", k)
        for k, (lbl, _) in PERSONAS.items(): s.persona.addItem(lbl, k)
        s.vrate = QSpinBox(); s.vrate.setRange(-5, 5); s.vrate.setToolTip("0 = normal speed")
        s.vname = QComboBox(); s.vname.addItem("Default Windows voice", "")
        prev = QPushButton("▶  Preview voice"); prev.clicked.connect(s.test_voice)
        f1.addRow("", s.speak_on); f1.addRow("Voice style", s.vstyle); f1.addRow("Personality", s.persona); f1.addRow("Speaking speed", s.vrate)
        f1.addRow("Built-in voice", s.vname); f1.addRow("", s.spk_notices); f1.addRow("", prev)
        c2, f2, v2 = mk_card("Microphone", "Choose whether the assistant listens by itself. The mic button turns red whenever the microphone is on.")
        s.listen = QComboBox(); s.listen.addItem("Manual - listen only after I tap 🎤 (recommended)", "manual"); s.listen.addItem("Auto-listen - start listening as soon as the overlay opens", "auto")
        f2.addRow("When the overlay opens", s.listen)
        c3, f3, _ = mk_card("Speech recognition", "Your AI model hears your voice directly. If it can't, Windows' built-in recognizer is used automatically. A Whisper-style service is optional and more accurate.")
        s.stt = QComboBox(); s.stt.addItems(["native", "transcribe"]); s.surl = QLineEdit(); s.smodel = QLineEdit()
        f3.addRow("Mode", s.stt); f3.addRow("Whisper-style URL", s.surl); f3.addRow("STT model", s.smodel)
        c4, f4, _ = mk_card("Online voice (optional)", "Higher-quality voices from ElevenLabs or an OpenAI-compatible service. Add the key in the “API keys” tab. Without a key the built-in voice is used.")
        s.tts = QComboBox(); s.tts.addItems(["system", "elevenlabs", "openai", "off"]); s.tvoice = QLineEdit(); s.tmodel = QLineEdit(); s.turl = QLineEdit()
        f4.addRow("Voice engine", s.tts); f4.addRow("Voice ID / name", s.tvoice); f4.addRow("TTS model", s.tmodel); f4.addRow("TTS URL (OpenAI-compatible)", s.turl)
        return mk_page("Voice", c1, c2, c3, c4)

    def refresh_voices(s):
        def work():
            vs = s.app.ov.speaker.sapi.voices() if s.app.ov.speaker.sapi.available() else []
            s.app.ov.gui_sig.emit(lambda: s._fill_voices(vs))
        threading.Thread(target=work, daemon=True).start()

    def _fill_voices(s, vs):
        cur = s.app.cfg.get("voice_name", ""); s.vname.clear(); s.vname.addItem("Default Windows voice", "")
        for v in vs: s.vname.addItem(v, v)
        s.vname.setCurrentIndex(max(0, s.vname.findData(cur)))

    def _display(s):
        c1, f1, v1 = mk_card("Target monitor", "Choose which monitor the overlay (and the Canvas, screenshots and area selection) uses.")
        s.disp = QComboBox(); row = QHBoxLayout(); ident = QPushButton("Identify monitors"); ident.clicked.connect(s.identify_screens)
        row.addWidget(s.disp, 1); row.addWidget(ident); f1.addRow("Open overlay on", row)
        s.disp_info = hint_label(""); v1.addWidget(s.disp_info)
        c2, f2, v2 = mk_card("On-screen explanations", "Explain / Summarize / Translate draw a teacher-style whiteboard: step cards, an animated "
                                                     "pointer line and a highlighted frame on the exact element. Its colour, size and position live in the Orb tab.")
        s.board_speak = Switch("Read explanation steps aloud"); f2.addRow("", s.board_speak)
        c3, f3, v3 = mk_card("How it works")
        v3.addWidget(hint_label("“Follow the mouse cursor” opens on whichever monitor the pointer is on when you press the hotkey. The monitor is then "
                                "kept for that session, so Screen control stays on the same display even while it moves the mouse. "
                                "If a chosen monitor is unplugged, the overlay falls back to the cursor's monitor. The emergency-stop screen corners "
                                "refer to the primary monitor."))
        return mk_page("Display", c1, c2, c3)

    def _orb(s):
        c1, f1, v1 = mk_card("Placement", "The overlay opens as a small animated AI orb. Hover it to open the full overlay; that overlay then "
                                                      "stays open until you close it or the AI starts thinking. Drag the orb itself to save a custom spot.")
        s.opos = QComboBox()
        for key, label in ORB_PLACES: s.opos.addItem(label, key)
        s.ox = QSpinBox(); s.oy = QSpinBox()
        for sp in (s.ox, s.oy): sp.setRange(-100000, 100000); sp.setSingleStep(10); sp.setSuffix(" px"); sp.setFixedWidth(110)
        crow = QHBoxLayout(); crow.setSpacing(8)
        for lbl, sp in (("X", s.ox), ("Y", s.oy)):
            q = QLabel(lbl); q.setObjectName("hint"); crow.addWidget(q); crow.addWidget(sp)
        crow.addStretch(); f1.addRow("Orb position", s.opos); f1.addRow("Custom coordinates", crow)
        use_now = QPushButton("Use the orb's current spot"); use_now.clicked.connect(s._orb_use_now)
        row = QHBoxLayout(); row.addWidget(use_now); row.addStretch(); f1.addRow("", row)
        s.opos.currentIndexChanged.connect(s._orb_changed)
        for sp in (s.ox, s.oy): sp.valueChanged.connect(s._orb_changed)
        v1.addWidget(hint_label("Changes here apply immediately and are saved right away. A custom spot is always kept "
                                "on a connected monitor, so the orb can never end up off-screen."))

        c2, f2, v2 = mk_card("Colour", "The orb is a small black hole: a coloured accretion disk and photon ring around a near-black core, "
                                         "with a soft aura of its own around it. The aura can match the energy colour or be completely different.")
        s.opreview = AIOrb(132, orb_color(s.app.cfg), aura_color(s.app.cfg))
        prow = QHBoxLayout(); prow.setSpacing(16); prow.addWidget(s.opreview, 0, Qt.AlignmentFlag.AlignVCenter)
        ptext = QVBoxLayout(); ptext.setSpacing(4)
        p1 = QLabel("Live preview"); p1.setObjectName("preview_title")
        p2 = hint_label("This is the real orb, not a picture. It updates as you change anything below.")
        ptext.addWidget(p1); ptext.addWidget(p2); ptext.addStretch(); prow.addLayout(ptext, 1)
        v2.insertLayout(min(2, v2.count()), prow)          # under the title + hint, above the colour rows
        s.orb_shared = Switch("Use one colour theme for the Orb and the Chat")
        s.orb_shared.toggled.connect(s._orb_changed); f2.addRow("", s.orb_shared)
        s.ocolor = QComboBox(); s.ccolor = QComboBox(); s.acolor = QComboBox()
        for hexv, label in ORB_COLORS:
            s.ocolor.addItem(label, hexv); s.ccolor.addItem(label, hexv); s.acolor.addItem(label, hexv)
        s.acolor.insertItem(0, "Match the orb colour", "")
        for combo in (s.ocolor, s.ccolor, s.acolor): combo.setMinimumWidth(130)
        s.swatch = QLabel(); s.swatch.setFixedSize(30, 24)
        s.cswatch = QLabel(); s.cswatch.setFixedSize(30, 24)
        s.aswatch = QLabel(); s.aswatch.setFixedSize(30, 24)
        s.ocolor_btn = QPushButton("Custom…"); s.ccolor_btn = QPushButton("Custom…"); s.acolor_btn = QPushButton("Custom…")
        s.ocolor_btn.clicked.connect(s._pick_orb_color); s.ccolor_btn.clicked.connect(s._pick_chat_color); s.acolor_btn.clicked.connect(s._pick_aura_color)
        s.ocolor.currentIndexChanged.connect(s._orb_preset); s.ccolor.currentIndexChanged.connect(s._chat_preset); s.acolor.currentIndexChanged.connect(s._aura_preset)
        ccol = QHBoxLayout(); ccol.setSpacing(8); ccol.addWidget(s.swatch); ccol.addWidget(s.ocolor, 1); ccol.addWidget(s.ocolor_btn)
        qcol = QHBoxLayout(); qcol.setSpacing(8); qcol.addWidget(s.cswatch); qcol.addWidget(s.ccolor, 1); qcol.addWidget(s.ccolor_btn)
        acol = QHBoxLayout(); acol.setSpacing(8); acol.addWidget(s.aswatch); acol.addWidget(s.acolor, 1); acol.addWidget(s.acolor_btn)
        f2.addRow("Energy colour", ccol); f2.addRow("Aura colour", acol); f2.addRow("Chat colour", qcol)

        c3, f3, v3 = mk_card("Size", "Small, Medium or Large - the black hole, its disk, its aura and the spot the chat grows out of all scale together.")
        s.osize = QComboBox()
        for key, label, _f in ORB_SIZES: s.osize.addItem(label, key)
        f3.addRow("Orb size", s.osize); s.osize.currentIndexChanged.connect(s._orb_changed)
        rb = QPushButton("Reset the Orb to defaults"); rb.clicked.connect(s._orb_reset)
        rrow = QHBoxLayout(); rrow.addWidget(rb); rrow.addStretch(); v3.addLayout(rrow)
        v3.addWidget(hint_label("Tip: a Large orb is easier to hover on a 4K or TV screen; Small keeps it out of the way."))
        return mk_page("Orb", c1, c2, c3)

    def _orb_coords_state(s):
        """The X / Y boxes only mean something for a custom spot; the rest of the time they mirror the live orb."""
        custom = s.opos.currentData() == "custom"
        s.ox.setEnabled(custom); s.oy.setEnabled(custom)
        shared = s.orb_shared.isChecked()
        for w in (s.ccolor, s.ccolor_btn): w.setEnabled(not shared)
        s.cswatch.setEnabled(not shared)

    def _paint_swatch(s):
        aura = getattr(s, "_aura_hex", "") or getattr(s, "_orb_hex", "#6c8cf5")
        for lbl, hexv, tip in ((s.swatch, getattr(s, "_orb_hex", "#6c8cf5"), "Energy colour"),
                               (s.cswatch, getattr(s, "_chat_hex", "#6c8cf5"), "Chat colour"),
                               (s.aswatch, aura, "Aura colour")):
            c = QColor(hexv)
            lbl.setStyleSheet(f"background:{hexv};border:1px solid rgba(255,255,255,60);border-radius:7px")
            lbl.setToolTip(f"{tip}: {c.name() if c.isValid() else hexv}")
        if getattr(s, "opreview", None) is not None:
            s.opreview.set_colors(getattr(s, "_orb_hex", "#6c8cf5"), aura)

    @staticmethod
    def _sync_combo(combo, hexv):
        """Select a stored colour, adding a Custom entry when it is not one of the presets."""
        combo.blockSignals(True)
        if hexv and combo.findData(hexv) < 0: combo.addItem("Custom", hexv)
        ix = combo.findData(hexv) if hexv else 0
        combo.setCurrentIndex(max(0, ix)); combo.blockSignals(False)

    def _orb_preset(s):
        hexv = s.ocolor.currentData()
        if hexv: s._orb_hex = hexv; s._paint_swatch(); s._orb_changed()

    def _chat_preset(s):
        hexv = s.ccolor.currentData()
        if hexv: s._chat_hex = hexv; s._paint_swatch(); s._orb_changed()

    def _aura_preset(s):
        hexv = s.acolor.currentData()
        if hexv is not None:
            s._aura_hex = hexv; s._paint_swatch(); s._orb_changed()

    def _pick_color(s, key, title):
        current = getattr(s, key, "") or getattr(s, "_orb_hex", "#6c8cf5")
        c = QColorDialog.getColor(QColor(current), s, title)
        if not c.isValid(): return
        setattr(s, key, c.name())
        combo = {"_orb_hex": s.ocolor, "_chat_hex": s.ccolor, "_aura_hex": s.acolor}[key]
        s._sync_combo(combo, c.name())
        s._paint_swatch(); s._orb_changed()

    def _pick_orb_color(s): s._pick_color("_orb_hex", "Orb energy colour")

    def _pick_chat_color(s): s._pick_color("_chat_hex", "Chat colour")

    def _pick_aura_color(s): s._pick_color("_aura_hex", "Orb aura colour")

    def _orb_use_now(s):
        """Adopt the orb's current on-screen position as the custom spot."""
        ov = getattr(s.app, "ov", None)
        r = ov.orb_rect() if ov is not None else None
        if r is None: return
        s._orb_loading = True
        s.ox.setValue(r.x()); s.oy.setValue(r.y())
        s.opos.setCurrentIndex(max(0, s.opos.findData("custom")))
        s._orb_loading = False
        s._orb_changed()

    def _orb_reset(s):
        s._orb_loading = True
        s.opos.setCurrentIndex(max(0, s.opos.findData(DEFAULTS["orb_position"])))
        s.osize.setCurrentIndex(max(0, s.osize.findData(DEFAULTS["orb_size"])))
        s.orb_shared.setChecked(DEFAULTS["orb_theme_shared"])
        s._orb_hex = DEFAULTS["orb_color"]; s._chat_hex = DEFAULTS["chat_color"]; s._aura_hex = DEFAULTS["orb_aura_color"]
        for combo, hexv in ((s.ocolor, s._orb_hex), (s.ccolor, s._chat_hex), (s.acolor, s._aura_hex)):
            s._sync_combo(combo, hexv)
        s.ox.setValue(0); s.oy.setValue(0)
        s._orb_loading = False
        s._paint_swatch(); s._orb_changed()

    def _orb_changed(s):
        """Apply Orb placement / colour / theme / size live (and persist), without waiting for Save.

        Only the setting that changed is written, the result is validated in one place (normalize_orb) and the
        widgets are re-synced from that validated config - so the UI can never show something the orb is not doing."""
        if getattr(s, "_orb_loading", False): return
        c = s.app.cfg
        c["orb_position"] = s.opos.currentData() or "bottom-right"
        if c["orb_position"] == "custom": c["orb_x"], c["orb_y"] = s.ox.value(), s.oy.value()
        c["orb_color"] = getattr(s, "_orb_hex", c.get("orb_color", "#6c8cf5"))
        c["orb_aura_color"] = getattr(s, "_aura_hex", c.get("orb_aura_color", ""))
        c["chat_color"] = getattr(s, "_chat_hex", c.get("chat_color", "#6c8cf5"))
        c["orb_theme_shared"] = s.orb_shared.isChecked()
        c["orb_size"] = s.osize.currentData() or "medium"
        normalize_orb(c)
        try: save_cfg(c)
        except Exception: pass
        ov = getattr(s.app, "ov", None)
        if ov is not None:
            ov.apply_orb_style()
            r = ov.orb_rect()
            s._orb_loading = True
            s.ox.setValue(r.x()); s.oy.setValue(r.y())        # show where the orb really is
            s._orb_loading = False
        s._paint_swatch(); s._orb_coords_state()

    def _memory(s):
        c, f, v = mk_card("Long-term memory"); s.memory_panel = MemoryPanel(s.app.memory); v.addWidget(s.memory_panel)
        return mk_page("Memory", c)

    LEVEL_COL = {"ok": "#7be3c0", "info": "#8ab4f8", "warn": "#ffc66d", "error": "#ff9aa8", "off": "#8b93a7"}

    def _connections(s):
        s.conn = {}; cards = []
        intro, _f, vi = mk_card("Connect your apps", "Press Connect on an app and it is linked straight away: there is nothing else to save. Messages from connected apps show up under 🔔 in the overlay, and you can answer from there. Press Disconnect any time.")
        cards.append(intro)
        for cid, cls in CONNECTORS.items():
            card, f, v = mk_card(f"{cls.icon}  {cls.name}", cls.blurb)
            st = QLabel(""); st.setTextFormat(Qt.TextFormat.RichText); st.setWordWrap(True); v.insertWidget(2, st)
            steps = hint_label(cls.STEPS); v.addWidget(steps); box = QWidget(); bf = QFormLayout(box); bf.setContentsMargins(0, 0, 0, 0); fields = {}
            for key, label, secret in cls.FIELDS:
                e = QLineEdit(); e.setEchoMode(QLineEdit.EchoMode.Password if secret else QLineEdit.EchoMode.Normal); bf.addRow(label, e); fields[key] = e
            v.addWidget(box); btn = QPushButton("Connect"); btn.setObjectName("save"); row = QHBoxLayout(); row.addWidget(btn); row.addStretch(); v.addLayout(row)
            btn.clicked.connect(lambda _, c=cid: s.toggle_conn(c)); s.conn[cid] = dict(st=st, fields=fields, box=box, btn=btn, steps=steps); cards.append(card)
        return mk_page("Connections", *cards)

    def toggle_conn(s, cid):
        hub = s.app.hub; w = s.conn[cid]
        if hub.wanted(cid) and hub.level.get(cid) != "error": hub.disconnect(cid)
        else: hub.connect(cid, {k: e.text() for k, e in w["fields"].items()})
        s.refresh_conn(cid)

    def refresh_conn(s, cid):
        hub = s.app.hub; w = s.conn[cid]; lvl = hub.level.get(cid, "off"); txt = hub.state.get(cid, "Not connected")
        active = hub.wanted(cid) and lvl in ("ok", "info", "warn")
        w["st"].setText(f"<span style='color:{s.LEVEL_COL.get(lvl, '#8b93a7')}'>●</span>  {html.escape(txt)}")
        w["btn"].setText("Disconnect" if active else ("Try again" if lvl == "error" else "Connect"))
        w["box"].setVisible(not active); w["steps"].setVisible(not active)

    def load_conns(s):
        saved = s.app.cfg.get("connections", {})
        for cid, w in s.conn.items():
            for k, e in w["fields"].items(): e.setText(str(saved.get(cid, {}).get(k, "")))
            s.refresh_conn(cid)

    def on_conn_status(s, cid, text, level="info"):
        if cid in s.conn: s.refresh_conn(cid)
        ov = getattr(s.app, "ov", None)
        if ov is not None and ov._drawer_on: ov._conn_line()

    def _data(s):
        c1, f1, v1 = mk_card("Secure vault", "Saved logins, encrypted with your master password. The assistant can ask this app to sign in to a website for you, "
                                              "but it never sees the username or password. Manage which website each login belongs to, and whether the assistant may use it, in the vault.")
        s.vault_ai = Switch("Let the assistant sign in to websites with my saved logins"); f1.addRow("", s.vault_ai)
        s.vsess = QComboBox()
        for lbl, m in (("Ask for the master password every time", 0), ("Stay unlocked for 5 minutes", 5), ("Stay unlocked for 15 minutes", 15), ("Stay unlocked for 30 minutes", 30)): s.vsess.addItem(lbl, m)
        f1.addRow("Unlock", s.vsess); s.vstat = hint_label(""); f1.addRow("Status", s.vstat)
        row = QHBoxLayout(); bv = QPushButton("Open secure vault…"); bv.clicked.connect(lambda: open_vault_manager(s.app.vault)); bl = QPushButton("Lock now")
        bl.clicked.connect(lambda: (s.app.vault.lock_now(), s.vault_status())); row.addWidget(bv); row.addWidget(bl); row.addStretch(); v1.addLayout(row)
        s.vtimer = QTimer(s); s.vtimer.timeout.connect(lambda: s.isVisible() and s.vault_status()); s.vtimer.start(1000)
        c2, f2, v2 = mk_card("Files", "config.json, memory.json and vault.bin live next to the program.")
        bf = QPushButton("Open data folder"); bf.clicked.connect(s.open_folder); v2.addWidget(bf, 0, Qt.AlignmentFlag.AlignLeft)
        c3, f3, v3 = mk_card("Updates", f"Version {APP_VERSION}. The app checks GitHub for a newer release and tells you.")
        s.auto_upd = Switch("Check for updates automatically"); f3.addRow("", s.auto_upd)
        bu = QPushButton("Check now"); bu.clicked.connect(lambda: s.app.check_updates(manual=True)); v3.addWidget(bu, 0, Qt.AlignmentFlag.AlignLeft)
        return mk_page("Data", c1, c2, c3)

    def vault_status(s):
        v = s.app.vault
        if not v.exists(): s.vstat.setText("No vault yet."); return
        left = v.seconds_left() if v.current() else 0
        s.vstat.setText(f"🔓 Unlocked - locks in {left // 60}:{left % 60:02d}" if left else "🔒 Locked")

    def open_folder(s):
        try: os.startfile(BASE)
        except Exception: subprocess.Popen(["explorer", BASE], creationflags=NO_WINDOW)

    # ---------- load / lifecycle ----------
    def load(s):
        c = s.app.cfg
        s.effort.setCurrentText(c["effort"]); s.sil.setValue(float(c["silence"])); s.confirm.setChecked(c["confirm_actions"])
        s.steps.setValue(int(c["max_steps"])); s.maxtok.setValue(int(c["max_tokens"])); s.sp_id.setText(c.get("spotify_client_id", "")); s.music.setCurrentText(c.get("music_service", "spotify")); s.auto_upd.setChecked(bool(c.get("auto_update", True)))
        for k, _ in HK_LABELS: s.edits[k].setText(c[k])
        s.provs = copy.deepcopy(c["providers"]); s.p_refresh()
        s.tts.setCurrentText(c["tts_provider"]); s.tkey.setText(c["tts_key"]); s.tvoice.setText(c["tts_voice"]); s.tmodel.setText(c["tts_model"]); s.turl.setText(c["tts_url"])
        s.stt.setCurrentText(c["stt_mode"]); s.surl.setText(c["stt_url"]); s.skey.setText(c["stt_key"]); s.smodel.setText(c["stt_model"])
        s.speak_on.setChecked(not c.get("muted")); s.spk_notices.setChecked(bool(c.get("speak_notices", True)))
        s.vstyle.setCurrentIndex(max(0, s.vstyle.findData(c.get("voice_style", "natural")))); s.persona.setCurrentIndex(max(0, s.persona.findData(c.get("voice_persona", "default"))))
        s.vrate.setValue(int(c.get("voice_rate", 0))); s.listen.setCurrentIndex(max(0, s.listen.findData(c.get("listen_mode", "manual"))))
        s.vault_ai.setChecked(bool(c.get("vault_ai", True))); s.vsess.setCurrentIndex(max(0, s.vsess.findData(int(c.get("vault_session_min", 5)))))
        s._snap = {k: c.get(k) for k in s.VOICE_KEYS}; s._saved = False; s.refresh_voices(); s.vault_status()
        s.refresh_displays(c.get("display", "cursor")); s.memory_panel.refresh(); s.load_conns(); s.status.setText("")
        s.models.load(); s.messaging.load()
        s._orb_loading = True
        normalize_orb(c)
        s.opos.setCurrentIndex(max(0, s.opos.findData(c.get("orb_position", "bottom-right"))))
        s.ox.setValue(_as_int(c.get("orb_x", 0), 0)); s.oy.setValue(_as_int(c.get("orb_y", 0), 0))
        s._orb_hex = c["orb_color"]; s._chat_hex = c["chat_color"]; s._aura_hex = c.get("orb_aura_color", "")
        s.orb_shared.setChecked(_as_bool(c.get("orb_theme_shared"), True))
        for combo, hexv in ((s.ocolor, s._orb_hex), (s.ccolor, s._chat_hex), (s.acolor, s._aura_hex)):
            s._sync_combo(combo, hexv)
        s._paint_swatch()
        s.osize.setCurrentIndex(max(0, s.osize.findData(c.get("orb_size", "medium"))))
        s.board_speak.setChecked(bool(c.get("board_speak", True)))
        s._orb_loading = False; s._orb_coords_state()
        # Snapshot of what the Orb controls showed. On save, only values the user actually changed are written:
        # a position changed elsewhere (dragging the orb, a re-open) is never replaced by a stale widget value.
        s._orb_snap = {k: c.get(k) for k in s.ORB_KEYS}

    VOICE_KEYS = ("tts_provider", "tts_key", "tts_voice", "tts_model", "tts_url", "voice_style", "voice_persona", "voice_rate", "voice_name", "muted")
    ORB_KEYS = ("orb_position", "orb_x", "orb_y", "orb_size", "orb_color", "orb_aura_color", "chat_color", "orb_theme_shared")

    def showEvent(s, e):
        if not e.spontaneous(): s.load()          # only on a real open - never wipe unsaved edits when restored from minimize
        super().showEvent(e)

    def closeEvent(s, e):
        for ed in s.edits.values():
            if ed.rec: ed._end(ed._prev, "")
        if s.recording: s.recording = None; s.app.apply_hotkeys()
        if not getattr(s, "_saved", True) and getattr(s, "_snap", None): s.app.cfg.update(s._snap)       # a voice preview must not outlive a cancelled dialog
        super().closeEvent(e)

    # ---------- display ----------
    def refresh_displays(s, sel=None):
        sel = sel if sel is not None else (s.disp.currentData() or s.app.cfg.get("display", "cursor"))
        s.disp.blockSignals(True); s.disp.clear()
        s.disp.addItem("Follow the mouse cursor", "cursor"); s.disp.addItem("Primary monitor", "primary")
        lines = []
        for i, sc in enumerate(QGuiApplication.screens()):
            s.disp.addItem(screen_label(i, sc), "name:" + sc.name()); lines.append(screen_label(i, sc))
        ix = s.disp.findData(sel); s.disp.setCurrentIndex(ix if ix >= 0 else 0); s.disp.blockSignals(False)
        s.disp_info.setText("Detected: " + "  |  ".join(lines) if lines else "No monitors detected")

    def identify_screens(s):
        for w in s._ids: w.close()
        s._ids = []
        for i, sc in enumerate(QGuiApplication.screens()):
            w = QLabel(str(i + 1)); w.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool | Qt.WindowType.WindowDoesNotAcceptFocus)
            w.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating); w.setAlignment(Qt.AlignmentFlag.AlignCenter)
            w.setStyleSheet("background:#3b5bdb;color:white;font:700 64px 'Segoe UI';border-radius:18px"); w.setFixedSize(120, 120)
            place_on(w, sc); g = sc.geometry(); w.move(g.x() + 30, g.y() + 30); w.show(); s._ids.append(w)
        QTimer.singleShot(1800, lambda ws=list(s._ids): [w.close() for w in ws])

    # ---------- API keys ----------
    def k_rebuild(s):
        while s.kform.rowCount(): s.kform.removeRow(0)
        s.krows = []
        if not s.provs: s.kform.addRow(hint_label("No providers yet - add one in the Providers tab."))
        for i, p in enumerate(s.provs, 1):
            w = SecretEdit("No key set" if p.get("key", "") == "" else ""); w.setText(p.get("key", ""))
            s.kform.addRow(f"{i}. {p['name']}  ({p['model']})", w); s.krows.append((p, w))

    def k_collect(s):
        for p, w in s.krows: p["key"] = w.text()

    def p_usage(s):
        u = s.app.ov.usage
        s.usage_lbl.setText("\n".join(f"{i}. {'●' if p.get('enabled', True) else '○'}  {p['name']} · {p['model']}  -  {u.line(p)}"
                                     for i, p in enumerate(s.provs, 1)) or "No providers yet.")

    # ---------- providers list ----------
    def p_refresh(s, sel=0):
        s.plist.clear(); s.plist.addItems([f"{i}. {'✔' if p.get('enabled', True) else '✖'} {p['name']} - {p['model']}"
                                           for i, p in enumerate(s.provs, 1)])
        if s.provs: s.plist.setCurrentRow(min(max(sel, 0), len(s.provs) - 1))
        s.k_rebuild(); s.p_usage()

    def p_add(s):
        s.k_collect(); d = ProviderDialog(parent=s)
        if d.exec() and d.result_p: s.provs.append(d.result_p); s.p_refresh(len(s.provs) - 1)

    def p_edit(s):
        r = s.plist.currentRow()
        if r < 0: return
        s.k_collect(); d = ProviderDialog(s.provs[r], parent=s)
        if d.exec() and d.result_p:
            d.result_p["id"] = s.provs[r].get("id") or d.result_p.get("id") or uuid.uuid4().hex
            s.provs[r] = d.result_p; s.p_refresh(r)

    def p_del(s):
        r = s.plist.currentRow()
        if r >= 0: s.k_collect(); del s.provs[r]; s.p_refresh(r)

    def p_move(s, d):
        r = s.plist.currentRow(); n = r + d
        if 0 <= r < len(s.provs) and 0 <= n < len(s.provs): s.k_collect(); s.provs[r], s.provs[n] = s.provs[n], s.provs[r]; s.p_refresh(n)

    def test_voice(s):
        c = s.app.cfg; c.update(tts_provider=s.tts.currentText(), tts_key=s.tkey.text(), tts_voice=s.tvoice.text().strip(), tts_model=s.tmodel.text().strip(),
                                tts_url=s.turl.text().strip(), voice_style=s.vstyle.currentData(), voice_rate=s.vrate.value(), voice_name=s.vname.currentData() or "", muted=False)
        s.app.ov.speaker.stop(); s.app.ov.speaker.say(f"Hi! This is the {VOICE_STYLES[s.vstyle.currentData()]['label']} voice. I can open apps, answer questions and do things for you.")

    # ---------- hotkeys ----------
    def _save_orb(s, c):
        """Persist the overlay design controls without ever clobbering a newer saved value with a default.

        For each Orb key: if this dialog's control still shows what was loaded, the value currently in the live
        config wins (that is where an orb drag writes). Only a control the user really changed overrides it.
        """
        snap = getattr(s, "_orb_snap", None) or {}
        custom = s.opos.currentData() == "custom"
        now = {"orb_position": s.opos.currentData() or "bottom-right",
               "orb_size": s.osize.currentData() or "medium",
               "orb_color": getattr(s, "_orb_hex", "#6c8cf5"),
               "orb_aura_color": getattr(s, "_aura_hex", ""),
               "chat_color": getattr(s, "_chat_hex", "#6c8cf5"),
               "orb_theme_shared": s.orb_shared.isChecked()}
        if custom:
            now["orb_x"] = int(s.ox.value()); now["orb_y"] = int(s.oy.value())
        for k, v in now.items():
            if v != snap.get(k): c[k] = v                  # edited here in this session
            elif k in c: pass                             # unchanged: keep the live (possibly just dragged) value
            elif k in snap: c[k] = snap[k]

    def reset_hk(s):
        for k, _ in HK_LABELS: s.edits[k].setText(DEFAULTS[k])

    def record(s, k):
        if s.recording: return
        s.recording = k; s.btns[k].setText("Press keys…"); s.app.pause_hotkeys()     # pause globals so the new combo doesn't fire an action
        s.edits[k].start()

    def on_captured(s, k, combo):
        if combo: s.edits[k].setText(combo)
        s.btns[k].setText("Change"); s.recording = None; s.app.apply_hotkeys()

    @staticmethod
    def valid(combo):
        parts = combo.split("+"); mods = {"ctrl", "alt", "shift", "windows", "left windows", "right windows", "alt gr"}
        if any(p in mods for p in parts[:-1]) and len(parts) > 1 and parts[-1] not in mods: return True
        return len(parts) == 1 and parts[0].startswith("f") and parts[0][1:].isdigit()

    def save(s):
        s.models.apply(); s.messaging.collect(s.app.cfg)
        try: s.app.ov.update_mode()
        except Exception: pass
        combos = {k: s.edits[k].text().strip().lower() for k, _ in HK_LABELS}
        for k, c in combos.items():
            if c and not s.valid(c):
                QMessageBox.warning(s, "Hotkey", f"“{c}” would fire while you type normally.\nUse a modifier (Ctrl/Alt/Shift/Win) + key, or an F-key."); return
        if len(set(c for c in combos.values() if c)) < len([c for c in combos.values() if c]):
            QMessageBox.warning(s, "Hotkey", "Two actions share the same hotkey."); return
        s.k_collect()
        s.app.cfg.update(providers=s.provs, effort=s.effort.currentText(), silence=round(s.sil.value(), 2),
                         confirm_actions=s.confirm.isChecked(), spotify_client_id=s.sp_id.text().strip(), music_service=s.music.currentText(), auto_update=s.auto_upd.isChecked(), max_steps=s.steps.value(), max_tokens=s.maxtok.value(), tts_provider=s.tts.currentText(),
                         tts_key=s.tkey.text(), tts_voice=s.tvoice.text().strip(), tts_model=s.tmodel.text().strip(),
                         tts_url=s.turl.text().strip(), stt_mode=s.stt.currentText(), stt_url=s.surl.text().strip(),
                         stt_key=s.skey.text(), stt_model=s.smodel.text().strip(), display=s.disp.currentData() or "cursor",
                         muted=not s.speak_on.isChecked(), speak_notices=s.spk_notices.isChecked(), voice_style=s.vstyle.currentData(), voice_persona=s.persona.currentData(),
                         voice_rate=s.vrate.value(), voice_name=s.vname.currentData() or "", listen_mode=s.listen.currentData(), vault_ai=s.vault_ai.isChecked(),
                         vault_session_min=s.vsess.currentData(), board_speak=s.board_speak.isChecked(), **combos)
        s._save_orb(s.app.cfg)
        s.app.vault.session_min = int(s.vsess.currentData())
        if s.app.vault.session_min == 0: s.app.vault.lock_now()
        normalize_orb(s.app.cfg)
        s._saved = True; s.app.ov.b_snd.blockSignals(True); s.app.ov.b_snd.setChecked(s.speak_on.isChecked()); s.app.ov.b_snd.blockSignals(False)
        try: save_cfg(s.app.cfg)
        except Exception as ex: QMessageBox.warning(s, "Settings", f"Couldn't write config.json: {ex}"); return
        s.app.apply_hotkeys(); s.app.ov.apply_display(); s.app.hub.apply(); s.close()

# One flat namespace across the package (it was split out of a single file); exporting
# everything, including the private helpers, keeps the behaviour identical.
__all__ = [n for n in globals() if not n.startswith('__')]
