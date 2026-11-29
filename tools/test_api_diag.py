"""API diagnostics: every failure is classified, no key leaks, and no attempt can hang.

The server is local HTTP; no real API key or Google request is involved.
"""
import http.server, json, os, sys, threading, time, types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if "sounddevice" not in sys.modules:
    try: import sounddevice  # noqa: F401
    except Exception:
        sd = types.ModuleType("sounddevice"); sd.InputStream = sd.RawOutputStream = sd.RawInputStream = object
        sys.modules["sounddevice"] = sd

from ai_overlay_lib import ai

fails, passed = [], [0]


def check(name, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + name + (("  :: " + str(detail)) if detail and not cond else ""))
    if cond: passed[0] += 1
    else: fails.append(name)


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a): pass

    def _json(self, code, obj, headers=None):
        data = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(data)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0); self.rfile.read(n)
        if self.path == "/ok":
            data = b'data: {"candidates":[{"content":{"parts":[{"text":"hi"}]},"finishReason":"STOP"}]}\n\n'
            self.send_response(200); self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked"); self.end_headers()
            self.wfile.write(("%X\r\n" % len(data)).encode() + data + b"\r\n0\r\n\r\n"); self.wfile.flush()
        elif self.path == "/503":
            self._json(503, {"error": {"message": "high demand", "status": "UNAVAILABLE"}})
        elif self.path == "/401":
            self._json(401, {"error": {"message": "invalid key", "status": "UNAUTHENTICATED"}})
        elif self.path == "/429":
            self._json(429, {"error": {"message": "quota exceeded"}}, {"Retry-After": "30"})
        elif self.path == "/slow":
            time.sleep(3.0); self._json(200, {"error": {"message": "late"}})
        else:
            self._json(404, {"error": {"message": "no route"}})


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"
SECRET = "SECRET-KEY-DO-NOT-LOG"


def prov(path, name="Mock", model="m"):
    return {"id": "id-" + path.strip("/"), "name": name, "enabled": True, "key": SECRET, "model": model,
            "url": BASE + path, "extra": {}, "vision": True, "audio": True}


def run(path, **kw):
    p = prov(path); diag = {}
    kw.setdefault("max_attempts", 1); kw.setdefault("first_timeout", 1.0)
    kw.setdefault("total_timeout", 5.0); kw.setdefault("diag", diag)
    try:
        ai.stream_chat(p, {"messages": [{"role": "user", "content": "hi"}]}, **kw)
        return diag, None
    except ai.AIError as ex:
        return diag, ex


# ---------- success ----------
diag, err = run("/ok")
check("a successful request records its configuration id and model",
      diag.get("provider_id") == "id-ok" and diag.get("model") == "m", diag)
check("success records the endpoint kind", diag.get("endpoint") == "openai-compatible", diag)
check("success records timing and status", diag.get("ok") is True and diag.get("attempts") and
      diag["attempts"][0]["status"] == 200 and diag["attempts"][0]["connect_ms"] is not None
      and diag["attempts"][0]["first_ms"] is not None and diag.get("total_ms") is not None, diag)
check("the API key never appears in diagnostics", SECRET not in json.dumps(diag), diag)

# ---------- server congestion ----------
t0 = time.time(); diag, err = run("/503", max_attempts=2, pre_response_timeout=3.0)
check("repeated 503 is classified as a server failure", err is not None and err.kind == "server", (err.kind if err else None, err))
check("every attempt is recorded with its status",
      len(diag["attempts"]) == 2 and all(a["status"] == 503 for a in diag["attempts"]) and diag["error_kind"] == "server", diag)
check("the failure happened before any streaming", diag["attempts"][-1]["stage"] == "pre-response", diag["attempts"])
check("two attempts stay bounded (no hang)", time.time() - t0 < 6.0, time.time() - t0)

# ---------- auth is not retried ----------
t0 = time.time(); diag, err = run("/401", max_attempts=3)
check("an authentication failure is classified and not retried",
      err is not None and err.kind == "auth" and len(diag["attempts"]) == 1, (diag.get("attempts"), err.kind if err else None))

# ---------- rate limit with a long Retry-After falls through fast ----------
t0 = time.time(); diag, err = run("/429", max_attempts=2, pre_response_timeout=2.0)
check("a rate limit is classified and not slept through",
      err is not None and err.kind == "rate_limit" and time.time() - t0 < 1.5 and len(diag["attempts"]) == 1,
      (err.kind if err else None, time.time() - t0, diag.get("attempts")))

# ---------- a stalled provider is abandoned within its budget ----------
t0 = time.time(); diag, err = run("/slow", first_timeout=0.4, pre_response_timeout=0.8, max_attempts=2, total_timeout=4.0)
check("a stalled provider times out and is classified",
      err is not None and err.kind == "timeout" and time.time() - t0 < 3.0, (err.kind if err else None, time.time() - t0))
check("the timeout stage is recorded", diag["attempts"][-1].get("timeout") in ("first", "total"), diag["attempts"])

# ---------- no route on this host: connection failure ----------
diag = {}
try:
    ai.stream_chat(prov("/ok", model="m") | {"url": "http://127.0.0.1:1/nope"}, {"messages": []},
                   first_timeout=0.6, total_timeout=2.0, max_attempts=1, diag=diag)
    check("an unreachable endpoint raises", False)
except ai.AIError as ex:
    check("a refused connection is classified as a network failure",
          ex.kind == "network" and diag.get("error_kind") == "network", (ex.kind, ex.message))
    check("the failed connect attempt is recorded with no status",
          diag.get("attempts") and diag["attempts"][0]["status"] is None and diag["attempts"][0]["connect_ms"] is None, diag)

# ---------- empty / interrupted responses stay distinguishable ----------
class Empty(Handler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0); self.rfile.read(n)
        self.send_response(200); self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked"); self.end_headers(); self.wfile.write(b"0\r\n\r\n"); self.wfile.flush()


srv2 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Empty)
threading.Thread(target=srv2.serve_forever, daemon=True).start()
p = prov("/ok") | {"url": f"http://127.0.0.1:{srv2.server_address[1]}/empty"}
diag = {}
try:
    ai.stream_chat(p, {"messages": [{"role": "user", "content": "hi"}]}, first_timeout=1.0, total_timeout=3.0,
                   max_attempts=1, diag=diag)
    check("an empty stream raises", False)
except ai.AIError as ex:
    check("an empty stream is its own failure kind", ex.kind == "empty" and diag.get("error_kind") == "empty", (ex.kind, ex.message))

srv.shutdown(); srv2.shutdown()
print("\n%d PASS / %d FAIL" % (passed[0], len(fails)))
sys.exit(1 if fails else 0)
