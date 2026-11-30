"""Modular action tools that run on the user's behalf.

Every tool is independent of the AI backend: the assistant can call it from a Local Model or an External API,
and the app's fast-intent parser can call it with no model at all. Tools return a ToolResult whose message is
what the app shows and speaks, so the real outcome is always reported instead of being guessed by the model.

WhatsApp is implemented with three interchangeable transports:
  dry_run  - default. Nothing leaves the machine; the message is written to whatsapp_outbox.jsonl.
  webhook  - POST JSON {"to","name","message"} to a local bridge / automation (Baileys, whatsapp-web.js, n8n...).
  cloud    - Meta WhatsApp Cloud API (token + phone number id).

Contacts live in whatsapp_contacts.json next to the app, are matched by name, alias or number, and an
ambiguous match (several people, or a missing number) NEVER sends: the tool asks a direct question instead.
"""
import difflib
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field

try:
    import requests
except Exception:            # pragma: no cover - requests is a project dependency
    requests = None


DEFAULT_WHATSAPP = {
    "enabled": True,
    "backend": "dry_run",              # dry_run | webhook | cloud
    "webhook_url": "",
    "webhook_secret": "",
    "token": "",
    "phone_number_id": "",
    "default_country_code": "",
}

BACKEND_LABELS = [("dry_run", "Dry run - save locally, send nothing"),
                  ("webhook", "Local bridge / webhook"),
                  ("cloud", "WhatsApp Cloud API (Meta)")]


@dataclass
class ToolResult:
    ok: bool
    message: str
    needs_input: str = ""              # a question the user must answer before the tool can act
    data: dict = field(default_factory=dict)

    def as_action_result(self):
        """(message, needs_input) — what chat.handle_actions appends to its result lines."""
        return (self.message + (f" {self.needs_input}" if self.needs_input else "")).strip(), bool(self.needs_input)


def _norm_name(s):
    s = str(s or "").strip().lower()
    s = re.sub(r"[\u200e\u200f]", "", s)
    return re.sub(r"\s+", " ", s)


def digits_only(s): return re.sub(r"\D", "", str(s or ""))


def normalize_phone(raw, default_cc=""):
    """Best-effort E.164 normalisation. Keeps a leading +; adds the configured country code if missing."""
    raw = str(raw or "").strip()
    if not raw: return ""
    cc = digits_only(default_cc)
    if raw.startswith("+"):
        return "+" + digits_only(raw)
    d = digits_only(raw)
    if not d: return ""
    if d.startswith("00"): return "+" + d[2:]
    if cc and not d.startswith(cc):
        return "+" + cc + d.lstrip("0")
    return "+" + d


def looks_like_number(q):
    d = digits_only(q)
    return len(d) >= 7 and len(d) >= len(re.sub(r"[\s()+\-.]", "", str(q))) - 1


def parse_whatsapp_command(text):
    """'send a WhatsApp message saying "Hi" to Dana' -> {"do":"whatsapp","to":"Dana","message":"Hi"}.

    Deterministic, so a direct messaging command works with no model round-trip in either inference mode.
    """
    t = " ".join(str(text or "").strip().split())
    if not t or "whatsapp" not in t.lower() and "whats app" not in t.lower():
        return None
    t = re.sub(r"^(?:(?:hey|ok|okay)[, ]+)?(?:(?:please|can you|could you|would you)[, ]+)+", "", t, flags=re.I)
    q = r"[\"'“”‘’]"
    patterns = [
        r"send (?:a |an )?(?:whatsapp |whats app )?message (?:saying |that says |reading |with (?:the )?text )?" + q + r"?(?P<msg>.+?)" + q + r"? to (?P<who>.+)$",
        r"send (?P<who>.+?) (?:a |an )?(?:whatsapp |whats app )?message (?:saying |that says |reading |with (?:the )?text )?" + q + r"?(?P<msg>.+?)" + q + r"?$",
        r"(?:whatsapp|whats app) (?P<who>.+?)(?: saying |: )" + q + r"?(?P<msg>.+?)" + q + r"?$",
        r"message (?P<who>.+?) on whatsapp(?: saying |: )" + q + r"?(?P<msg>.+?)" + q + r"?$",
    ]
    for pat in patterns:
        m = re.fullmatch(pat, t, re.I)
        if not m: continue
        who = m.group("who").strip().strip(q + " ,")
        msg = m.group("msg").strip().strip(q + " ,")
        who = re.sub(r"^(?:to|my|the)\s+", "", who, flags=re.I)
        if who and msg: return {"do": "whatsapp", "to": who, "message": msg}
    return None


class WhatsAppTool:
    """Resolve a contact and send one text message, or explain exactly why it could not be sent."""

    id = "whatsapp"
    name = "WhatsApp"
    blurb = ("Send a WhatsApp message to a saved contact or a phone number. Contacts are matched by name, alias "
             "or number; several matches or a missing number stop the send and ask you which one you meant.")

    def __init__(self, base_dir):
        self.base = base_dir
        self.contacts_path = os.path.join(base_dir, "whatsapp_contacts.json")
        self.outbox_path = os.path.join(base_dir, "whatsapp_outbox.jsonl")
        self._lock = threading.Lock()

    # ---------- contacts ----------
    def load_contacts(self):
        try:
            data = json.load(open(self.contacts_path, encoding="utf-8"))
        except Exception:
            return []
        if isinstance(data, dict): data = data.get("contacts", [])
        out = []
        if isinstance(data, list):
            for c in data:
                if not isinstance(c, dict): continue
                name = str(c.get("name") or "").strip()
                if not name: continue
                out.append({"name": name, "phone": str(c.get("phone") or "").strip(),
                            "aliases": [str(a).strip() for a in (c.get("aliases") or []) if str(a).strip()]})
        return out

    def save_contacts(self, contacts):
        with self._lock:
            tmp = self.contacts_path + ".tmp"
            json.dump(contacts, open(tmp, "w", encoding="utf-8"), indent=2, ensure_ascii=False)
            os.replace(tmp, self.contacts_path)

    def add_contact(self, name, phone, aliases=None):
        """Save a contact. A name without a number is allowed: resolve() then asks for the number instead of guessing."""
        name, phone = str(name or "").strip(), str(phone or "").strip()
        if not name: return False, "Give the contact a name."
        if phone and not digits_only(phone): return False, "That phone number has no digits in it."
        contacts = self.load_contacts()
        # Re-adding the same name + number updates that contact; the SAME NAME with a different number is kept as a
        # second person, so resolve() can report the genuine ambiguity instead of silently picking one.
        contacts = [c for c in contacts
                    if not (_norm_name(c["name"]) == _norm_name(name) and digits_only(c.get("phone")) == digits_only(phone))]
        contacts.append({"name": name, "phone": phone, "aliases": list(aliases or [])})
        contacts.sort(key=lambda c: _norm_name(c["name"]))
        self.save_contacts(contacts)
        return True, f"Saved {name}."

    def remove_contact(self, name):
        contacts = self.load_contacts()
        keep = [c for c in contacts if _norm_name(c["name"]) != _norm_name(name)]
        if len(keep) == len(contacts): return False, f"No contact called {name}."
        self.save_contacts(keep)
        return True, f"Removed {name}."

    def import_csv(self, path):
        """Import contacts from a CSV with name,phone[,alias1,alias2…] columns."""
        import csv as _csv
        added = 0
        try:
            with open(path, newline="", encoding="utf-8-sig") as f:
                for row in _csv.reader(f):
                    if not row or len(row) < 2: continue
                    name, phone = row[0].strip(), row[1].strip()
                    if not name or _norm_name(name) in ("name", "contact", "full name"): continue
                    ok, _ = self.add_contact(name, phone, [x.strip() for x in row[2:] if x.strip()])
                    added += 1 if ok else 0
        except Exception as ex:
            return False, f"Could not import that CSV ({ex})."
        return True, f"Imported {added} contact(s)."

    def resolve(self, query, cfg=None):
        """(contact, candidates, reason). contact is None when the name is ambiguous or has no number."""
        cfg = cfg or {}
        q = str(query or "").strip().strip("\"'")
        contacts = self.load_contacts()
        if not q: return None, [], "Who should I message? Give a contact name or a phone number."
        if looks_like_number(q) and not re.search(r"[A-Za-z\u0590-\u05FF]", q):
            phone = normalize_phone(q, (cfg.get("whatsapp") or {}).get("default_country_code", ""))
            saved = next((c for c in contacts if digits_only(c.get("phone")) == digits_only(phone)), None)
            return (saved or {"name": q, "phone": phone, "aliases": []}), [], ""

        nq = _norm_name(q)
        exact = [c for c in contacts if _norm_name(c["name"]) == nq or any(_norm_name(a) == nq for a in c.get("aliases") or [])]
        matches = exact or [c for c in contacts
                            if nq in _norm_name(c["name"]) or any(nq in _norm_name(a) for a in c.get("aliases") or [])]
        if not matches:
            scored = sorted(((difflib.SequenceMatcher(None, nq, _norm_name(c["name"])).ratio(), c) for c in contacts),
                            key=lambda x: x[0], reverse=True)
            matches = [c for r, c in scored if r >= 0.78][:5]
        if len(matches) > 1:
            names = ", ".join(c["name"] for c in matches[:6])
            return None, matches, f"I found {len(matches)} contacts matching “{q}” ({names}). Which one do you mean?"
        if not matches:
            return None, [], f"I don't have a contact called “{q}”. Tell me the phone number, or add it in Settings → Messaging."
        c = matches[0]
        if not digits_only(c.get("phone")):
            return None, [c], f"{c['name']} has no phone number saved. Add it in Settings → Messaging."
        return c, [], ""

    # ---------- sending ----------
    def _record_outbox(self, payload, status):
        try:
            with self._lock:
                with open(self.outbox_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps({**payload, "status": status, "ts": time.time()}, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _send_webhook(self, conf, payload):
        url = str(conf.get("webhook_url") or "").strip()
        if not url: raise RuntimeError("no webhook URL is set (Settings → Messaging)")
        if not url.lower().startswith(("http://", "https://")): raise RuntimeError("the webhook URL must start with http:// or https://")
        if requests is None: raise RuntimeError("the requests package is missing")
        headers = {"Content-Type": "application/json"}
        if conf.get("webhook_secret"): headers["X-Webhook-Secret"] = str(conf["webhook_secret"])
        r = requests.post(url, json=payload, headers=headers, timeout=15)
        if r.status_code >= 300: raise RuntimeError(f"the bridge answered HTTP {r.status_code}")
        ref = ""
        try:
            j = r.json(); ref = str(j.get("id") or j.get("message_id") or j.get("messageId") or "")
        except Exception:
            pass
        return ref

    def _send_cloud(self, conf, payload):
        pid, token = str(conf.get("phone_number_id") or "").strip(), str(conf.get("token") or "").strip()
        if not pid or not token: raise RuntimeError("the Cloud API phone number id and token are not set (Settings → Messaging)")
        if requests is None: raise RuntimeError("the requests package is missing")
        body = {"messaging_product": "whatsapp", "recipient_type": "individual",
                "to": digits_only(payload["to"]), "type": "text", "text": {"preview_url": False, "body": payload["message"]}}
        r = requests.post(f"https://graph.facebook.com/v21.0/{pid}/messages",
                          headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
                          json=body, timeout=20)
        if r.status_code >= 300:
            detail = ""
            try: detail = str((r.json().get("error") or {}).get("message") or "")[:140]
            except Exception: detail = (r.text or "")[:140]
            raise RuntimeError(f"the Cloud API refused the message (HTTP {r.status_code}{': ' + detail if detail else ''})")
        try: return str(((r.json().get("messages") or [{}])[0]).get("id") or "")
        except Exception: return ""

    def send(self, contact, message, cfg):
        conf = {**DEFAULT_WHATSAPP, **((cfg or {}).get("whatsapp") or {})}
        phone = normalize_phone(contact.get("phone", ""), conf.get("default_country_code", ""))
        if not phone: return ToolResult(False, f"WhatsApp: {contact.get('name')} has no usable phone number.")
        payload = {"to": phone, "name": contact.get("name", ""), "message": message}
        backend = str(conf.get("backend") or "dry_run")
        if backend == "dry_run":
            self._record_outbox({**payload, "backend": "dry_run"}, "saved (not sent)")
            return ToolResult(False, f"WhatsApp dry run: the message to {contact.get('name')} ({phone}) was saved to "
                                     f"whatsapp_outbox.jsonl — nothing was sent. Choose a real transport in Settings → Messaging.",
                              data={"dry_run": True, "to": phone})
        try:
            if backend == "webhook": ref = self._send_webhook(conf, payload)
            elif backend == "cloud": ref = self._send_cloud(conf, payload)
            else: return ToolResult(False, f"WhatsApp: unknown transport “{backend}”.")
        except Exception as ex:
            self._record_outbox({**payload, "backend": backend}, "failed")
            return ToolResult(False, f"WhatsApp failed: {ex}")
        self._record_outbox({**payload, "backend": backend, "ref": ref}, "sent")
        return ToolResult(True, f"WhatsApp message sent to {contact.get('name')} ({phone})" + (f", id {ref[:24]}" if ref else "") + ".",
                          data={"to": phone, "ref": ref})

    def execute(self, action, cfg):
        conf = {**DEFAULT_WHATSAPP, **((cfg or {}).get("whatsapp") or {})}
        if not conf.get("enabled", True):
            return ToolResult(False, "WhatsApp is turned off in Settings → Messaging.")
        message = str(action.get("message") or action.get("text") or action.get("body") or "").strip()
        if not message:
            return ToolResult(False, "WhatsApp: the message is empty.", needs_input="What should the message say?")
        contact, candidates, reason = self.resolve(action.get("to") or action.get("contact") or action.get("name"), cfg)
        if contact is None:
            return ToolResult(False, "WhatsApp: not sent.", needs_input=reason,
                              data={"candidates": [c.get("name") for c in candidates]})
        res = self.send(contact, message, cfg)
        res.data.setdefault("contact", contact.get("name"))
        return res


# ---------- registry ----------
_TOOLS = {}


def get_tool(tool_id, base_dir):
    key = (tool_id, os.path.abspath(base_dir))
    if key not in _TOOLS:
        if tool_id == "whatsapp": _TOOLS[key] = WhatsAppTool(base_dir)
        else: raise KeyError(tool_id)
    return _TOOLS[key]


def whatsapp_tool(base_dir): return get_tool("whatsapp", base_dir)


def run_tool(action, cfg, base_dir):
    """Execute one tool action ({'do': 'whatsapp', 'to':…, 'message':…}) and return a ToolResult."""
    kind = str((action or {}).get("do") or "").lower()
    if kind == "whatsapp": return get_tool("whatsapp", base_dir).execute(action, cfg)
    return ToolResult(False, f"{kind}: unknown tool.")


def tool_actions_doc():
    """Prompt text describing tool actions, kept next to their implementation."""
    return ("- whatsapp {to, message}: send a WhatsApp text. `to` is a contact name or a phone number. "
            "Omit the block and ask a short question instead when the person or the message is unclear.")


def describe_tool_action(a):
    who = str(a.get("to") or a.get("contact") or a.get("name") or "").strip()
    return f"Message {who or 'a contact'} on WhatsApp"
