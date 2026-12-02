# AI Overlay — Project Blueprint

This document describes how the overlay is put together, how a request flows, how the UI is kept responsive and
how user settings (especially the overlay position and inference mode) are stored and protected.

## 1. Architecture & data flow

```
ai_overlay.py                entry point: builds every symbol, starts App
└── ai_overlay_lib/
    ├── core.py              config load/save, provider presets, prompts, action parsing, memory, HTTP session
    ├── accounts.py          encrypted vault (scrypt + Fernet)
    ├── system.py            screenshots, screen geometry, app launch/close, window control, warm-up
    ├── voice.py             recorder, speaker (system/SAPI, ElevenLabs, OpenAI), transcription
    ├── widgets.py           orb visuals, whiteboard, canvas, notification cards, shared widgets
    ├── panel.py             overlay stylesheet
    ├── orb_animation.py     orb paint/animation maths
    ├── chat_animation.py    unfold geometry, spring settling, hover easing
    ├── chat.py              Overlay widget: orb ⇄ chat, state machine, streaming, actions
    ├── dialogs.py           Settings, SetupWizard, ModelPanel, OllamaSetupDialog, Messaging
    ├── scanner.py           local file scanning (text, PDF, code, archives, images)
    ├── tools.py             local tool layer (WhatsApp transports, contacts, outbox)
    ├── local_models.py      GGUF catalogue, downloads, llama.cpp / Ollama provider, runtime probe cache
    ├── ollama_setup.py      install / start / pull Ollama with status, retry and cancel
    └── app.py               App controller (tray, hotkeys, updates), SafeApplication, main()
```

**Request flow**

1. `Overlay.user_ask()` (typed text, microphone, file, or whiteboard action) increments a request id, picks the
   target monitor and chooses a provider chain.
2. `Overlay.providers()` builds that chain from the persisted backend:
   * `api` → the saved provider list in priority order (`ai.provider_chain`),
   * `local` → the local provider first (llama.cpp server or Ollama) + the API list as a last resort,
   * `auto` → the same as `local` but the API fallback is silent.
   The local runtime's health comes from `LocalModelManager`'s **cached** probe; a cold cache schedules a
   background refresh instead of blocking.
3. A daemon thread (`Overlay.worker` → `worker_run`) prepares images, builds the body and streams the answer
   through `ai.stream_chat` with bounded connect / first-token / idle / total deadlines.
4. Streaming deltas return to the GUI thread through a Qt signal (`partial`). `on_partial` only stores text and
   arms a 45 ms coalescing timer; `_flush_stream` repaints at most ~22 times a second. Text is never parsed per
   token.
5. On completion, `on_finished` shows the answer, parses action blocks and `handle_actions` runs local tools in
   worker threads, reporting real `[OK] / [FAILED] / [WAITING]` outcomes back through signals.

**Settings & config**

`core.load_cfg()` merges bundled defaults → `config.json` (→ `config.json.bak` only if the main file is
damaged). `core.save_cfg()` normalises, serialises to memory, writes a temp file with `fsync`, keeps the previous
file as `.bak` and atomically swaps it in. `Memory` (`memory.json`), usage counters and the vault live beside it.
Settings and the overlay share the same `cfg` dict, so mode/theme/position changes apply live.

**Inference layer**

* API: any OpenAI-compatible endpoint (OpenRouter, Gemini native SSE, OpenAI, Groq, LM Studio, custom).
* Local llama.cpp: `LocalModelManager` downloads a GGUF, starts `llama-server` on 127.0.0.1 and exposes an
  OpenAI-compatible `/v1` provider.
* Local Ollama: `ollama_setup` installs (official installer), starts the daemon, pulls a small model and the
  manager exposes `http://127.0.0.1:11434/v1`.
  Both local runtimes are provider dicts, so scanning, actions and WhatsApp work identically in every mode.

## 2. Performance & crash-safety design

* **No network or disk work on the GUI thread for state:** runtime health is a single shared probe with a
  2.5 s TTL; `status()`, the header chip, Settings' 2.5 s timer and `providers()` read the snapshot. Refreshes run
  in a worker thread. Downloads, model pulls, server starts, file scans, transcription, streaming and tool
  execution all run off the UI thread and report through Qt signals.
* **Throttled rendering:** streamed text is coalesced (45 ms) and repainted at most ~22 fps; the orb repaints at
  1/3 rate when idle; window resizes glide on a critically damped spring instead of restarting animations.
* **Bounded waits:** every HTTP stage has a timeout; a watchdog returns the overlay to idle if a worker dies.
* **Cleanup:** timers are single-shot or stopped on close; animation groups are stopped and `deleteLater()`d;
  the cursor, pill, board, recorder and speaker are reset when the overlay closes or is stopped.
* **Crash containment:** `SafeApplication.notify()` catches exceptions raised in Qt slots (PyQt would otherwise
  abort the process), `sys.excepthook` and `threading.excepthook` log the rest to `crash.log`, and the user sees
  a non-fatal notice. Worker failures already fall back per request and per provider.

## 3. Settings persistence schema

`config.json` (next to the app) is a single JSON object; the keys that matter for the overlay design are:

| Key | Meaning |
| --- | --- |
| `backend` | `api` \| `local` \| `auto` — the inference selector |
| `local_runtime` | `auto` \| `llama` \| `ollama` |
| `local_model`, `local_ollama_model`, `local_port`, `local_ctx` | local runtime selection |
| `orb_position` | corner/edge/center key or `custom` |
| `orb_x`, `orb_y` | saved custom coordinates (any real coordinate is kept) |
| `orb_size`, `orb_color`, `orb_aura_color`, `chat_color`, `orb_theme_shared` | orb/chat design |
| `display` | target monitor (`cursor` \| `primary` \| `name:<screen>`) |
| `providers`, `setup_done`, `whatsapp`, `scan_max_mb` | inference and tool configuration |

**Protection rules**

1. `normalize_orb()` / `normalize_backend()` repair invalid values in place on load *and* save, so a hand-edited
   or corrupt value can never hide the orb or point at an unknown backend.
2. Atomic writes + `config.json.bak` + `config.json.corrupt` mean an interrupted write or damaged file is
   recovered, never replaced by defaults. A recovery is reported in the UI.
3. Settings only writes an Orb value when its control actually changed during that dialog session; otherwise the
   live value (for example a fresh orb drag) wins. Defaults are never written over an existing saved value.
4. Dragging the orb writes `orb_position="custom"` with its coordinates immediately.
