"""The AI request pipeline: provider selection, bounded streaming, retries and context compaction.

Reliability rules encoded here:
  * a request can never wait forever: connect, first-token, idle-gap and total deadlines are bounded,
  * temporary congestion (503 / 429 / 5xx / a timed-out connect) is retried with exponential backoff,
    jitter and the provider's own Retry-After/RetryInfo hint instead of failing immediately,
  * a stream that already produced text is never retried (that would duplicate the answer),
  * direct Google keys use Gemini's native SSE endpoint, which also reports exact token usage and lets us
    control the thinking budget; a rejected native request falls back to the OpenAI-compatible endpoint,
  * history is compacted (newest turns + a short digest of older ones) so prompts do not grow without bound.
"""
import json, random, threading, time

import requests

from .core import SESSION, short_error, subst

CONNECT_TIMEOUT = 8.0          # TCP/TLS connect
FIRST_TOKEN_TIMEOUT = 20.0     # no first byte/token -> retry (the old 25 s read timeout was fatal)
IDLE_TIMEOUT = 30.0            # a gap between tokens longer than this means the stream is dead
TOTAL_TIMEOUT = 95.0           # hard ceiling for ALL attempts of one request
PROVIDER_READY_TIMEOUT = 30.0  # when other providers are waiting: give one provider this long to START answering
MAX_ATTEMPTS = 3               # one try + two retries; avoids hammering a struggling endpoint
RETRY_BASE = 1.6               # 1.6 s, 3.2 s ... plus jitter
RETRY_CAP = 30.0               # never sleep longer than this (even if Retry-After asks for more)
HISTORY_ITEMS = 8              # recent messages sent verbatim (4 exchanges)
HISTORY_CHARS = 3600           # ... within this character budget
SUMMARY_CHARS = 360            # compressed digest of the turns that fall out of the window
RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504}
NO_RETRY_STATUS = {400, 401, 403, 404, 405, 413, 422}
GEMINI_HOST = "generativelanguage.googleapis.com"


def classify_failure(status=None, message=""):
    """A stable failure category, so every stage of a request is distinguishable instead of 'Gemini failed'.

    Kinds: auth | rate_limit | not_found | request | server | timeout | network | tls | stream | blocked |
    cancelled | empty | unknown.
    """
    if status in (401, 403): return "auth"
    if status == 429: return "rate_limit"
    if status == 404: return "not_found"
    if status in (408, 504): return "timeout"
    if isinstance(status, int) and 500 <= status <= 599: return "server"
    if status == 400: return "request"
    m = str(message or "").lower()
    if any(k in m for k in ("tls", "ssl", "certificate")): return "tls"
    if any(k in m for k in ("name resolution", "dns", "could not connect", "connection failed", "network")): return "network"
    if any(k in m for k in ("timed out", "timeout", "no response", "took too long", "did not respond")): return "timeout"
    if "interrupted" in m: return "stream"
    if "blocked" in m: return "blocked"
    if "cancelled" in m or "canceled" in m: return "cancelled"
    if "empty response" in m or "only reasoning" in m: return "empty"
    return "unknown"


class AIError(Exception):
    """A readable failure from one provider. `partial` holds any text already received; `kind` the category."""

    def __init__(s, message, status=None, delay=0.0, partial="", kind=""):
        super().__init__(message)
        s.message, s.status, s.delay, s.partial = message, status, delay, partial
        s.kind = kind or classify_failure(status, message)


# ---------- context ----------
def _digest(messages, limit=SUMMARY_CHARS):
    """A free, local summary of dropped turns: who said what, one clipped line each."""
    bits = []
    for m in messages:
        text = " ".join(str(m.get("content") or "").split())
        if not text: continue
        bits.append(("You: " if m.get("role") == "user" else "Me: ") + text[:64])
    out = " · ".join(bits)
    if len(out) > limit:
        out = out[:limit].rsplit(" ", 1)[0].rstrip(" ,;·") + "…"
    return out


def trim_history(messages, max_items=HISTORY_ITEMS, max_chars=HISTORY_CHARS, summarize=True):
    """Newest complete turns within a budget, preceded by a compact digest of the older ones.

    The digest keeps names, decisions and unfinished tasks in context while costing a fraction of the
    tokens the dropped turns would have cost. Recent turns stay verbatim for coherent follow-ups.
    """
    msgs = [m for m in (messages or []) if isinstance(m, dict) and m.get("role") in ("user", "assistant")]
    kept, used = [], 0
    for m in reversed(msgs):
        text = str(m.get("content") or "")
        if kept and (len(kept) >= max_items or used + len(text) > max_chars):
            break
        kept.append({"role": m["role"], "content": text})
        used += len(text)
    kept.reverse()
    dropped = msgs[:len(msgs) - len(kept)]
    while kept and kept[0]["role"] == "assistant":
        dropped.append(kept.pop(0))
    out = []
    summary = _digest(dropped) if (summarize and dropped) else ""
    if summary: out.append({"role": "user", "content": "Earlier conversation (compressed): " + summary})
    out += kept
    return out


def _merge(messages):
    """Some providers reject two consecutive messages with the same role."""
    out = []
    for m in messages:
        if out and out[-1]["role"] == m["role"]:
            a, b = out[-1]["content"], m["content"]
            if isinstance(a, str) and isinstance(b, str): joined = a + "\n\n" + b
            elif isinstance(a, list) and isinstance(b, list): joined = a + b
            elif isinstance(a, list): joined = a + [{"type": "text", "text": b}]
            else: joined = [{"type": "text", "text": a}] + b
            out[-1] = {"role": m["role"], "content": joined}
        else:
            out.append(dict(m))
    return out


def build_parts(text, screen_b64=None, attach_b64=None, audio_b64=None):
    """The user message parts for one request.

    A manually attached image and the live screen capture are DIFFERENT sources and may coexist: each is
    introduced by its own short label, so the model can never confuse which pixels are which. The screen
    capture always comes second (it is the one the click coordinates refer to).
    """
    parts = [{"type": "text", "text": text or "Answer the user's spoken request in the attached audio."}]
    if attach_b64:
        parts.append({"type": "text", "text": "The next image is the IMAGE THE USER ATTACHED to this message."})
        parts.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + attach_b64}})
    if screen_b64:
        parts.append({"type": "text", "text": "The next image is the CURRENT SCREEN CAPTURE (all x,y coordinates refer to this image)."})
        parts.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + screen_b64}})
    if audio_b64:
        parts.append({"type": "input_audio", "input_audio": {"data": audio_b64, "format": "wav"}})
    return parts


def build_body(cfg, provider, system, history, user_parts, stream=True, kind="chat", effort=None):
    """OpenAI-shaped body. `history` is already compacted by trim_history (never trim twice: the digest
    would be treated as a real turn and could be summarised again)."""
    messages = [{"role": "system", "content": system}]
    messages += history or []
    messages.append({"role": "user", "content": user_parts})
    body = {"stream": bool(stream), "max_tokens": int(cfg.get("max_tokens", 600)),
            "messages": _merge(messages), "model": provider.get("model", "")}
    if kind in ("explain", "summarize", "translate"):
        body["max_tokens"] = max(body["max_tokens"], 800)      # the board JSON needs a little more room
    body.update(subst(provider.get("extra") or {}, effort or cfg.get("effort", "low")))
    return body


def provider_chain(providers, cool=None, usage=None, now=None):
    """Eligible providers in EXACTLY the saved/displayed order.

    This is the single source of truth for priority. It never sorts by quota, model, cooldown or usage: doing
    that silently created a second priority order in the backend. A provider is skipped only when it cannot
    possibly be attempted (disabled, missing URL/model, or missing key for a non-local endpoint), and a failed
    provider falls through to the next entry in this same list.

    `cool` and `usage` are accepted for call-site compatibility but deliberately do not affect the order.
    """
    out = []
    for p in providers or []:
        if not isinstance(p, dict): continue
        url = str(p.get("url") or "")
        if not (p.get("enabled", True) and url and p.get("model")): continue
        local = any(h in url for h in ("localhost", "127.0.0.1"))
        if not (p.get("key") or local): continue
        out.append(p)
    return out


# ---------- Gemini native wire format ----------
def gemini_model(provider):
    """The plain model id for a direct Google key, or None when this is a gateway/custom URL."""
    try:
        from urllib.parse import urlparse
        host = (urlparse(str(provider.get("url") or "")).hostname or "").lower()
    except Exception:
        return None
    if host != GEMINI_HOST or not provider.get("key"):
        return None
    model = str(provider.get("model") or "").strip()
    model = model.split(":", 1)[0]                        # models/x:generateContent
    if model.startswith("models/"): model = model[7:]
    if "/" in model: model = model.rsplit("/", 1)[-1]      # google/gemini-...
    return model or None


def gemini_native_url(provider):
    model = gemini_model(provider)
    if not model: return None
    return f"https://{GEMINI_HOST}/v1beta/models/{model}:streamGenerateContent?alt=sse"


def _data_url(value):
    """'data:image/jpeg;base64,AAA' -> (mime, AAA)."""
    if not isinstance(value, str) or not value.startswith("data:"): return None, None
    head, _, data = value.partition(",")
    mime = head[5:].split(";", 1)[0] or "application/octet-stream"
    return mime, data


def _gemini_parts(content):
    """OpenAI content (string or typed parts) -> Gemini parts."""
    if isinstance(content, str):
        return [{"text": content}] if content else []
    out = []
    for p in content or []:
        if not isinstance(p, dict): continue
        kind = p.get("type")
        if kind == "image_url" or "image_url" in p:
            url = p.get("image_url") or {}
            url = url.get("url") if isinstance(url, dict) else url
            mime, data = _data_url(url)
            if data: out.append({"inlineData": {"mimeType": mime, "data": data}})
        elif kind == "input_audio" or "input_audio" in p:
            a = p.get("input_audio") or {}
            fmt = str(a.get("format") or "wav")
            if a.get("data"): out.append({"inlineData": {"mimeType": "audio/" + fmt, "data": a["data"]}})
        else:
            text = p.get("text")
            if text: out.append({"text": str(text)})
    return out


def gemini_thinking(model, effort):
    """Thinking control for the model generation.

    Gemini 3/4 use `thinkingLevel` (budget is deprecated there and can intermittently 400); Gemini 2.5
    Flash can disable thinking entirely, 2.5 Pro has a floor. This is the largest avoidable token cost
    for short voice replies: thinking tokens are billed as output tokens.
    """
    level = str(effort or "low").strip().upper()
    if level not in ("MINIMAL", "LOW", "MEDIUM", "HIGH"): level = "LOW"
    m = str(model or "").lower()
    if "gemini-4" in m or "gemini-3" in m:
        return {"thinkingLevel": level}
    if "2.5" in m:
        if "pro" in m:
            return {"thinkingBudget": {"MINIMAL": 128, "LOW": 1024, "MEDIUM": 8192, "HIGH": 24576}[level]}
        return {"thinkingBudget": {"MINIMAL": 0, "LOW": 0, "MEDIUM": 8192, "HIGH": 24576}[level]}
    return {}


def gemini_body(body, model, effort="low"):
    """Convert the OpenAI-shaped request we already build into Gemini's native format."""
    system, contents = [], []
    for m in body.get("messages") or []:
        if m.get("role") == "system":
            system.append(str(m.get("content") or ""))
            continue
        role = "model" if m.get("role") == "assistant" else "user"
        parts = _gemini_parts(m.get("content"))
        if not parts: continue
        if contents and contents[-1]["role"] == role: contents[-1]["parts"] += parts
        else: contents.append({"role": role, "parts": parts})
    gen = {"maxOutputTokens": int(body.get("max_tokens") or 600)}
    for src, dst in (("temperature", "temperature"), ("top_p", "topP"), ("topP", "topP"),
                     ("top_k", "topK"), ("topK", "topK"), ("seed", "seed")):
        if src in body and body[src] is not None: gen[dst] = body[src]
    stop = body.get("stop")
    if isinstance(stop, str): gen["stopSequences"] = [stop]
    elif isinstance(stop, list) and stop: gen["stopSequences"] = stop[:5]
    think = gemini_thinking(model, effort)
    if think: gen["thinkingConfig"] = think
    out = {"contents": contents or [{"role": "user", "parts": [{"text": ""}]}], "generationConfig": gen}
    if any(system): out["systemInstruction"] = {"parts": [{"text": "\n\n".join(system)}]}
    return out


# ---------- stream parsing ----------
def _text_of(content):
    if isinstance(content, str): return content
    if isinstance(content, list):
        return "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    return ""


def _extract(j):
    """(answer delta, reasoning delta, finish reason) from OpenAI, OpenRouter or Gemini chunks."""
    if not isinstance(j, dict): return "", "", ""
    ch = j.get("choices")
    if isinstance(ch, list) and ch:
        c = ch[0] if isinstance(ch[0], dict) else {}
        d = c.get("delta") or c.get("message") or {}
        finish = str(c.get("finish_reason") or "")
        if isinstance(d, dict):
            return _text_of(d.get("content")), _text_of(d.get("reasoning_content") or d.get("reasoning")), finish
        return _text_of(c.get("text")), "", finish
    cands = j.get("candidates")
    if isinstance(cands, list) and cands:
        cand = cands[0] if isinstance(cands[0], dict) else {}
        parts = (cand.get("content") or {}).get("parts") or []
        answer, thought = [], []
        for p in parts:
            if not isinstance(p, dict): continue
            (thought if p.get("thought") else answer).append(str(p.get("text") or ""))
        return "".join(answer), "".join(thought), str(cand.get("finishReason") or "")
    return "", "", ""


def _add_usage(total, part):
    """Sum the exact counts of separate HTTP attempts (a stream's own chunks are already de-duplicated by max)."""
    if total is None or not part: return
    for k in ("prompt", "output", "thoughts", "total"):
        try: total[k] = int(total.get(k, 0) or 0) + int(part.get(k, 0) or 0)
        except (TypeError, ValueError): pass


def _capture_usage(j, out):
    """Exact token counts when the provider reports them (Gemini: every chunk; OpenAI: final)."""
    if out is None or not isinstance(j, dict): return
    u = j.get("usageMetadata") or j.get("usage")
    if not isinstance(u, dict): return
    pairs = (("prompt", ("promptTokenCount", "prompt_tokens")),
             ("output", ("candidatesTokenCount", "completion_tokens")),
             ("thoughts", ("thoughtsTokenCount",)),
             ("total", ("totalTokenCount", "total_tokens")))
    for dst, keys in pairs:
        for k in keys:
            try:
                if u.get(k) is not None: out[dst] = max(int(out.get(dst, 0)), int(u[k]))
            except (TypeError, ValueError): pass


def _blocked_reason(j):
    pf = j.get("promptFeedback") if isinstance(j, dict) else None
    if isinstance(pf, dict) and pf.get("blockReason"):
        return str(pf.get("blockReason")).lower().replace("_", " ")
    return ""


def _answer_from_obj(j):
    text, _reason, finish = _extract(j)
    if text: return text
    if isinstance(j, dict):
        for key in ("text", "response", "output_text"):
            if isinstance(j.get(key), str): return j[key]
        err = j.get("error")
        if isinstance(err, dict): raise AIError(str(err.get("message") or err)[:200])
        blocked = _blocked_reason(j)
        if blocked: raise AIError(f"the prompt was blocked ({blocked})", status=400)
        if finish: raise AIError(f"the model stopped ({finish.lower().replace('_', ' ')})")
    return ""


def _retryable(ex):
    kind = getattr(ex, "kind", "") or classify_failure(ex.status, ex.message)
    if kind in ("auth", "request", "not_found", "blocked", "cancelled"): return False
    if ex.status in NO_RETRY_STATUS: return False
    if ex.status in RETRY_STATUS: return True
    if kind in ("server", "timeout", "network", "rate_limit"): return True
    msg = str(ex.message or "").lower()
    return any(k in msg for k in ("high demand", "temporar", "unavailable", "overload", "try again",
                                  "timeout", "timed out", "could not connect", "connection", "no response",
                                  "empty response"))


def _retry_delay(ex, attempt):
    if ex.delay and ex.delay > 0: return min(RETRY_CAP, float(ex.delay))
    return min(RETRY_CAP, RETRY_BASE * (2 ** (attempt - 1))) + random.uniform(0, 0.4)


def _wait(seconds, stop):
    """Sleep in small slices so the stop button / a new request cancels immediately."""
    end = time.time() + max(0.0, seconds)
    while time.time() < end:
        if stop is not None:
            try:
                if stop(): return True
            except Exception: pass
        time.sleep(min(0.15, max(0.0, end - time.time())))
    return False


def _stream_once(url, hdrs, body, on_delta, on_first, on_reason, on_open, stop, cut_at,
                 first_timeout, idle_timeout, deadline, usage_out, metrics=None):
    state = {"first": False, "aborted": None, "reasoning": False, "finish": ""}
    if metrics is not None:
        metrics.update({"stage": "connect", "http_status": None, "connect_ms": None, "first_ms": None,
                        "streamed": False, "timeout": None, "budget_ms": int(max(0.0, first_timeout) * 1000)})
    box = {"r": None}
    text = []

    def close():
        r = box.get("r")
        for obj in (r, getattr(r, "raw", None)):
            try:
                if obj is not None: obj.close()
            except Exception:
                pass

    def abort(why):
        if why == "first" and state["first"]: return
        state["aborted"] = state["aborted"] or why
        close()

    # A pending POST cannot be interrupted by closing a response we do not have yet, so the socket read
    # timeout itself must not outlive the time this attempt is allowed to take. Without this, a provider
    # that accepts the connection and then stalls can block the whole fallback chain.
    read_timeout = max(0.25, min(idle_timeout, first_timeout))
    left = max(0.5, deadline - time.time())
    t_first = threading.Timer(min(first_timeout, left), lambda: abort("first")); t_first.daemon = True
    t_total = threading.Timer(left, lambda: abort("total")); t_total.daemon = True
    t_first.start(); t_total.start()
    started = time.time()
    try:
        try:
            r = SESSION.post(url, json=body, stream=True, timeout=(min(CONNECT_TIMEOUT, read_timeout), read_timeout), headers=hdrs)
        except requests.exceptions.SSLError as ex:
            raise AIError(f"TLS error ({str(ex)[:100]})", kind="tls")
        except requests.exceptions.ConnectTimeout:
            if metrics is not None: metrics.update({"timeout": "first", "stage": "connect"})
            raise AIError(f"connection timed out after {min(CONNECT_TIMEOUT, read_timeout):.1f} s", kind="timeout")
        except requests.exceptions.ReadTimeout:
            if metrics is not None: metrics.update({"timeout": "first", "stage": "pre-response"})
            raise AIError(f"no response in {read_timeout:.1f} s", kind="timeout")
        except requests.exceptions.ConnectionError as ex:
            raise AIError(f"could not connect ({str(ex)[:100]})", kind="network")
        except Exception as ex:
            raise AIError(f"could not connect ({str(ex)[:100]})", kind="network")
        box["r"] = r
        if metrics is not None:
            metrics["connect_ms"] = int((time.time() - started) * 1000)
            metrics["http_status"] = int(r.status_code)
            metrics["stage"] = "pre-response"
        if r.status_code != 200:
            msg, delay = short_error(r)
            raise AIError(msg, status=r.status_code, delay=delay)
        if on_open: on_open(r.headers)
        ctype = str(r.headers.get("content-type") or "").lower()
        if state["aborted"]:                                  # a JSON response that arrived after the deadline
            raise AIError("no response in %.1f s" % first_timeout if state["aborted"] == "first"
                          else "took too long")
        if "event-stream" not in ctype and "application/json" in ctype:
            try: j = r.json()
            except Exception: raise AIError("unreadable response")
            _capture_usage(j, usage_out)
            answer = _answer_from_obj(j)                  # a provider that ignored stream: true
            if not answer: raise AIError("empty response")
            state["first"] = True; t_first.cancel()
            if metrics is not None:
                metrics["first_ms"] = int((time.time() - started) * 1000); metrics["stage"] = "done"
            if on_first: on_first()
            if on_delta: on_delta(answer)
            return answer
        for raw in r.iter_lines(chunk_size=64):           # small reads: a long chunk_size buffers the first tokens
            if stop is not None:
                try:
                    if stop(): raise AIError("cancelled")
                except AIError: raise
                except Exception: pass
            if state["aborted"]:
                raise AIError("no response in %.1f s" % first_timeout if state["aborted"] == "first"
                              else "took too long", partial="".join(text))
            if not raw: continue
            line = raw.decode("utf-8", "replace").strip()
            if not line or line.startswith(":") or line.startswith("event:"): continue
            if line.startswith("data:"): data = line[5:].strip()
            elif line.startswith("{"): data = line
            else: continue
            if data in ("[DONE]", "DONE"): break
            try: j = json.loads(data)
            except ValueError: continue
            _capture_usage(j, usage_out)
            if isinstance(j, dict) and isinstance(j.get("error"), dict):
                err = j["error"]
                raise AIError(str(err.get("message") or err)[:200], status=err.get("code"))
            blocked = _blocked_reason(j)
            if blocked: raise AIError(f"the prompt was blocked ({blocked})", status=400)
            delta, reason, finish = _extract(j)
            if finish: state["finish"] = finish
            if reason:
                state["reasoning"] = True
                if on_reason: on_reason(reason)
            if not delta: continue
            if not state["first"]:
                state["first"] = True; t_first.cancel()
                if metrics is not None:
                    metrics["first_ms"] = int((time.time() - started) * 1000); metrics["stage"] = "stream"
                if on_first: on_first()
            if metrics is not None: metrics["streamed"] = True
            text.append(delta)
            full = "".join(text)
            if on_delta: on_delta(full)
            if cut_at is not None:
                end = cut_at(full)
                if end:
                    return full[:end]
            if time.time() > deadline:
                raise AIError("took too long", partial=full)
        full = "".join(text)
        if state["aborted"]:
            raise AIError("no response in %.1f s" % first_timeout if state["aborted"] == "first"
                          else "took too long", partial=full)
        if not full:
            if state["finish"] and state["finish"].upper() in ("SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT"):
                raise AIError("the response was blocked by the safety filter", kind="blocked")
            raise AIError("only reasoning was returned" if state["reasoning"] else "empty response", kind="empty")
        if metrics is not None: metrics["stage"] = "done"
        return full
    except AIError as ex:
        if metrics is not None:
            metrics["stage"] = "stream" if metrics.get("streamed") else "pre-response"
            if state["aborted"]: metrics["timeout"] = state["aborted"]
            if not ex.kind: ex.kind = classify_failure(ex.status, ex.message)
        raise
    except Exception as ex:
        full = "".join(text)
        why = state["aborted"]
        if metrics is not None:
            metrics["stage"] = "stream" if metrics.get("streamed") else "pre-response"
            if why: metrics["timeout"] = why
        if why == "first": raise AIError(f"no response in {first_timeout:.1f} s", partial=full, kind="timeout")
        if why == "total": raise AIError(f"no complete answer after {int(time.time() - started)} s", partial=full, kind="timeout")
        if full: raise AIError(f"connection interrupted ({str(ex)[:110]})", partial=full, kind="stream")
        raise AIError(f"connection failed ({str(ex)[:110]})", kind="network")
    finally:
        t_first.cancel(); t_total.cancel(); close()


def stream_chat(provider, body, headers=None, on_delta=None, on_first=None, on_reason=None,
                on_open=None, stop=None, cut_at=None, usage_out=None, effort=None, on_retry=None,
                first_timeout=FIRST_TOKEN_TIMEOUT, idle_timeout=IDLE_TIMEOUT,
                total_timeout=TOTAL_TIMEOUT, max_attempts=MAX_ATTEMPTS, pre_response_timeout=None,
                diag=None):
    """POST one request and consume the stream, calling on_delta(full_text) as content arrives.

    Retries temporary congestion with exponential backoff + jitter, honouring Retry-After/RetryInfo.
    `on_retry(message, delay, attempt)` is called before each wait so the UI can say what is happening.

    `pre_response_timeout` bounds the time spent trying to get the FIRST token (including all retries).
    Once text starts, the normal total/idle deadlines apply, so a long answer is never cut short just because
    another provider is configured. When it expires the caller moves to the next provider immediately instead
    of waiting through a long Retry-After.

    `diag`, when given, is filled with non-sensitive diagnostics for THIS configuration: its id / name / model,
    the endpoint kind, and one record per HTTP attempt (status, connect time, time to first token, timeout stage,
    failure kind). Keys, headers and message contents are never recorded.

    Returns the full answer; raises AIError with a readable reason (and any partial text).
    """
    hdrs = {"Accept": "text/event-stream", "Content-Type": "application/json"}
    hdrs.update(headers or {})
    started_all = time.time()
    if diag is not None:
        diag.clear()
        diag.update({"provider_id": provider.get("id"), "name": provider.get("name"),
                     "model": provider.get("model"), "endpoint": "openai-compatible",
                     "attempts": [], "ok": False, "error_kind": "", "total_ms": None})
    native_url = gemini_native_url(provider)
    url, payload_hdrs, payload = provider.get("url", ""), hdrs, body
    native = False
    if native_url:
        try:
            url = native_url
            payload = gemini_body(body, gemini_model(provider), effort or "low")
            payload_hdrs = {"Accept": "text/event-stream", "Content-Type": "application/json",
                            "x-goog-api-key": str(provider.get("key", "")).strip()}
            native = True
        except Exception:
            url, payload_hdrs, payload = provider.get("url", ""), hdrs, body
    compat = (provider.get("url", ""), hdrs, body)
    start = time.time()
    deadline = start + total_timeout
    ready_deadline = start + min(total_timeout, float(pre_response_timeout)) if pre_response_timeout else None
    last = None
    def finish_diag(ok, kind=""):
        if diag is None: return
        diag["ok"] = bool(ok); diag["error_kind"] = kind
        diag["endpoint"] = "gemini-native" if native else "openai-compatible"
        diag["total_ms"] = int((time.time() - started_all) * 1000)

    try:
        for attempt in range(1, max(1, int(max_attempts)) + 1):
            now = time.time()
            if ready_deadline is not None and now >= ready_deadline:
                why = f"provider did not respond within {float(pre_response_timeout):.1f} s"
                raise AIError(f"{last.message} ({why})" if last else why,
                              last.status if last else None, last.delay if last else 0.0,
                              kind=getattr(last, "kind", "") or "timeout")
            first_budget = first_timeout
            if ready_deadline is not None: first_budget = max(0.5, min(first_timeout, ready_deadline - now))
            attempt_usage, metrics = {}, {}
            rec = {"attempt": attempt, "status": None, "kind": "", "connect_ms": None,
                   "first_ms": None, "timeout": None, "stage": "connect"}
            if diag is not None: diag["endpoint"] = "gemini-native" if native else "openai-compatible"; diag["attempts"].append(rec)
            try:
                try:
                    answer = _stream_once(url, payload_hdrs, payload, on_delta, on_first, on_reason, on_open, stop,
                                          cut_at, first_budget, idle_timeout, deadline, attempt_usage, metrics)
                    rec.update({"status": metrics.get("http_status"), "kind": "", "connect_ms": metrics.get("connect_ms"),
                                "first_ms": metrics.get("first_ms"), "timeout": metrics.get("timeout"),
                                "stage": metrics.get("stage")})
                    finish_diag(True)
                    return answer
                finally:
                    _add_usage(usage_out, attempt_usage)              # each HTTP attempt is counted once, even on failure
            except AIError as ex:
                last = ex
                rec.update({"status": metrics.get("http_status") if metrics.get("http_status") is not None else ex.status,
                            "kind": ex.kind, "connect_ms": metrics.get("connect_ms"),
                            "first_ms": metrics.get("first_ms"), "timeout": metrics.get("timeout"),
                            "stage": metrics.get("stage") or ("stream" if metrics.get("streamed") else "pre-response")})
                if ex.partial:
                    finish_diag(False, ex.kind); raise                  # never replay text the user already saw
                if native and ex.status in (400, 404, 405, 415):
                    native = False                                    # unexpected native rejection: use the compat URL
                    url, payload_hdrs, payload = compat
                    if on_retry: on_retry("native endpoint refused this model, using the compatible endpoint", 0, attempt)
                    continue
                if ready_deadline is not None and time.time() >= ready_deadline:
                    finish_diag(False, ex.kind or "timeout")
                    raise AIError(f"{ex.message} (provider did not respond within {float(pre_response_timeout):.1f} s)",
                                  ex.status, ex.delay, kind=ex.kind or "timeout")
                if not _retryable(ex) or attempt >= max_attempts:
                    finish_diag(False, ex.kind)
                    if attempt > 1: raise AIError(f"{ex.message} (after {attempt} attempts)", ex.status, ex.delay, kind=ex.kind)
                    raise
                delay = _retry_delay(ex, attempt)
                if ready_deadline is not None and delay > 4.0:
                    finish_diag(False, ex.kind)
                    raise AIError(f"{ex.message} (provider asked to wait {delay:.0f} s; switching provider)", ex.status, ex.delay, kind=ex.kind)
                limit = deadline if ready_deadline is None else min(deadline, ready_deadline)
                if time.time() + delay >= limit:
                    why = "before switching provider" if ready_deadline is not None else "to retry"
                    finish_diag(False, ex.kind)
                    raise AIError(f"{ex.message} (no time left {why})", ex.status, ex.delay, kind=ex.kind)
                if on_retry: on_retry(ex.message, delay, attempt)
                if _wait(delay, stop):
                    finish_diag(False, "cancelled")
                    raise AIError("cancelled", kind="cancelled")
    except AIError as ex:
        finish_diag(False, getattr(ex, "kind", ""))
        raise
    raise last or AIError("empty response")
