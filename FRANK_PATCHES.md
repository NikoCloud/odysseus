# Frank Patches

All Odysseus customizations for the Frank deployment live on the `frank` branch.
This file tracks every change so they remain reviewable and easy to rebase when
upstream advances.

**Rebased onto `upstream/dev` 9d7a3d6 on 2026-06-11** (294 commits absorbed).
Upstream relicensed MIT → **AGPLv3**; this branch is AGPL-derived from here on
(accepted knowingly — fine for personal use, fork can never go back to MIT).
Rebase strategy: the frank branch is kept **squashed to one deployment-layer
commit** plus follow-up fixes; pre-rebase 9-commit history preserved on
`frank-pre-agpl-rebase`. On each future rebase: squash, rebase, re-resolve
the injection lines, and re-check every hook that *overrides* an upstream
method against upstream's current implementation (see Patch 7 for why).

---

## Remote setup

```bash
# upstream = pewdiepie-archdaemon/odysseus (read-only pull)
# origin   = NikoCloud/odysseus (push target)
git fetch upstream
git rebase upstream/dev       # or upstream/main
# resolve conflicts (should be trivial after plugin refactor — see §Plugin Plan)
git push --force-with-lease origin frank
```

---

## Plugin Architecture Plan

**Goal:** reduce every Frank patch to a single injection line in each upstream file.
All logic lives in `src/frank_ext/`. When upstream merges, you only re-check those
injection lines — not the logic inside them.

### Planned layout

```
src/frank_ext/
  __init__.py
  llm_hooks.py        ← Patches 1, 4, 5
  agent_hooks.py      ← Patches 3, 8, 9
  vision_hooks.py     ← Patch 6
  context_hooks.py    ← Patch 7
  chat_hooks.py       ← Patch 10
```

### Injection points (one line per upstream file)

| Upstream file | Injection line | Patches covered |
|---|---|---|
| `src/llm_core.py` | `from src.frank_ext.llm_hooks import apply; apply(globals())` | 1, 4, 5 |
| `src/agent_loop.py` | `from src.frank_ext.agent_hooks import apply; apply(globals())` | 3, 8, 9 |
| `src/chat_helpers.py` | `from src.frank_ext.vision_hooks import patch_vision; patch_vision()` | 6 |
| `core/models.py` | `from src.frank_ext.context_hooks import patch_session; patch_session(Session)` | 7 |
| `routes/chat_routes.py` | `from src.frank_ext.chat_hooks import get_chat_kwargs; ...` | 10 |

### Update procedure (post-refactor)

1. `git fetch upstream && git rebase upstream/dev`
2. For each conflicted file, check if the injection line survived
3. If not: re-add it (one line) — the logic in `frank_ext/` is unchanged
4. Update `frank_ext/` module only if upstream changed a function signature
   that the hook depends on
5. *(Once Patch 14 is live)* `grep -rn "import do_manage_memory" --include="*.py"`
   — must match **only** `src/ai_interaction.py` itself. A new from-import
   elsewhere would bypass the `memory_hooks` wrapper (it rebinds the module
   attribute); re-point the new call site through the module attribute, or
   move the wrapper. See FRANK_MEMORY_SPEC.md §Injection points.
6. `git push --force-with-lease origin frank`

**Status:** refactor not yet done. Current patches are inline. Do the refactor
before the next upstream merge.

---

## Patch index

| # | File(s) | What | Status |
|---|---------|------|--------|
| 1 | `src/llm_core.py` | `chat_template_kwargs` thinking toggle + llama.cpp sampler params | ✅ Active |
| 2 | `src/frank_identity.py` *(new)* | Frank persona loader — reads files from `~/agent-q-memory/` | ✅ Active |
| 3 | `src/agent_loop.py` | Wire `frank_identity.build_preamble()` into `_AGENT_PREAMBLE` | ✅ Active |
| 4 | `src/llm_core.py` | Dead-host cooldown + connect timeout tuning for llama-server | ✅ Active |
| 5 | `src/llm_core.py` | SSE keepalive (immediate + 8s interval) | ⚠️ Uncertain — see note |
| 6 | `routes/chat_helpers.py` | `llamacpp_supports_vision()` — capability-based vision detection | ✅ Active |
| 7 | `core/models.py` | Thought preservation — re-inject `<think>` blocks into context | ✅ Active |
| 8 | `src/agent_loop.py` | On-demand tool schema injection at invocation time | ✅ Active |
| 9 | `src/agent_loop.py` | Compact mode: preserve `_AGENT_PREAMBLE`, strip `_API_AGENT_RULES` | ✅ Active |
| 10 | `routes/chat_routes.py` | Chat mode `enable_thinking: false` kwarg | ✅ Active |
| 11 | `static/js/chat.js` | Probe timer 10s → 45s, removed auto-abort countdown | ✅ Active |
| 12 | `src/search/content.py` | Catch `HTTPStatusError` (4xx/5xx) in `fetch_webpage_content` | ✅ Active |
| 13 | `launch-windows.ps1` | Bind host `0.0.0.0` for Tailscale access | ✅ Active |
| 14 | `src/memory.py`, `src/ai_interaction.py` | Frank Memory Vault — markdown vault storage + continuity (spec: FRANK_MEMORY_SPEC.md, 2 injection lines) | ✅ Active |

---

## Patch 1 — llm_core.py: llama.cpp sampler params + thinking toggle

**Problem:** Odysseus sends only `temperature`/`max_tokens` to local llama-server.
Qwen3.6-27B needs `chat_template_kwargs`, `top_k`, `min_p`, `repeat_penalty`, `dry_*`.

**Change:** Add `_is_llamacpp_url()` detector + optional `chat_template_kwargs` and
`llamacpp_extra` dicts to `stream_llm`, `llm_call`, `llm_call_async`. Injected only
for local endpoints; cloud providers ignore them.

**Sampler constants:**
```python
# Thinking ON (agent mode)
temp=0.6, top_p=0.95, top_k=20, min_p=0

# Thinking OFF (chat mode)
temp=0.7, top_p=0.80, presence_penalty=1.5

# DRY repetition mitigation (Q4-quantized KV cache)
repeat_penalty=1.05, dry_multiplier=0.8, dry_base=1.75,
dry_allowed_length=2, dry_penalty_last_n=-1
```

**Plugin target:** `src/frank_ext/llm_hooks.py`

---

## Patch 2 — frank_identity.py (new file)

**Problem:** `_AGENT_PREAMBLE` is a hardcoded generic string. Frank has a persistent
identity defined in `~/agent-q-memory/`: `identity.md`, `soul.md`, `user.md`,
`methodology.md`.

**Change:** `frank_identity.py` exposes `build_preamble(identity_dir)`. Reads
whichever files exist, concatenates with section headers. Falls back to the upstream
generic preamble if no identity directory is configured.

**Identity dir:** `C:\Users\mizua\agent-q-memory\` (set via `FRANK_IDENTITY_DIR` env var)

**Files loaded (all optional):**
- `identity.md` — who Frank is, capabilities, relationship with user
- `soul.md` — values, personality, communication style
- `user.md` — persistent facts about Niko
- `methodology.md` — Frank's reasoning/work approach

Files are read at process start and cached. Restart to pick up edits.

**Plugin target:** stays as `src/frank_identity.py` — already standalone.

---

## Patch 3 — agent_loop.py: dynamic preamble

**Change:** Replace hardcoded `_AGENT_PREAMBLE` with `frank_identity.build_preamble()`.
One line change at module load.

**Plugin target:** `src/frank_ext/agent_hooks.py`

---

## Patch 4 — llm_core.py: dead-host tuning + connect timeout

**Problem:** llama-server is slow to accept connections mid-inference (heavy model,
MTP speculative decoding active). Default connect timeout of 3s caused spurious dead-
host marking. Default fail threshold of 2 was too sensitive.

**Changes:**
```python
DEAD_HOST_COOLDOWN = 5.0    # was 20.0 — shorter lockout before retry
_HOST_FAIL_THRESHOLD = 4    # was 2 — more tolerant of mid-inference delays
stream_timeout = httpx.Timeout(connect=15.0, ...)  # was 3.0
```

**Plugin target:** `src/frank_ext/llm_hooks.py`

---

## Patch 5 — llm_core.py: SSE keepalive

**Problem:** Long prefill silences (no tokens emitted) caused browser/proxy to drop
SSE connection. Applied immediate keepalive on connection open plus 8s interval.

**⚠️ Status: UNCERTAIN.** The connection drops were later attributed to the frontend
probe timer (Patch 11), not to SSE silence. This patch may not be necessary. Has not
been confirmed as actively fixing anything. Leave in place but do not treat as
confirmed.

**Change:**
```python
# Immediate keepalive on connection open
yield ': keep-alive\n\n'

# 8s interval during prefill silence
try:
    line = await asyncio.wait_for(_line_iter.__anext__(), timeout=8.0)
except asyncio.TimeoutError:
    yield ': keep-alive\n\n'
    continue
```

**Plugin target:** `src/frank_ext/llm_hooks.py`

---

## Patch 6 — chat_helpers.py: capability-based vision detection

**Problem:** `model_supports_vision()` used a keyword list. `Qwen3.6-27B-abliterated-
Gaston-MTP-Q6_K` matched no keywords, so vision was disabled even though `--mmproj`
was loaded.

**Change:** Added `llamacpp_supports_vision(url)` — queries `/v1/models` and checks
`capabilities` array for `"multimodal"`. Called before the keyword fallback.

```python
def llamacpp_supports_vision(url: str) -> Optional[bool]:
    """Returns True if llama-server reports multimodal capability."""
    # queries /v1/models, checks m.get('capabilities', []) for 'multimodal'
```

**Plugin target:** `src/frank_ext/vision_hooks.py`

---

## Patch 7 — core/models.py: thought preservation

**Problem:** `clean_thinking_for_save()` strips `<think>` blocks before saving to DB
(correct — UI should not show raw reasoning). But `get_context_messages()` was not
re-injecting them when building API context, so the model never saw its own prior
reasoning on subsequent turns, defeating `--preserve_thinking`.

**Change:** `get_context_messages()` checks `metadata["thinking"]` on each assistant
message and reconstructs `<think>\n...\n</think>\n{content}` before sending to API.

```python
if d["metadata"].get("thinking"):
    d = {
        "role": "assistant",
        "content": f'<think>\n{d["metadata"]["thinking"]}\n</think>\n{d["content"]}',
    }
```

**Status:** Active but not yet verified end-to-end. Cannot confirm Frank is actually
referencing prior reasoning without a specific test. Verify before the next upstream
merge.

**Rebase hazard (bit us 2026-06-11):** this hook *replaces*
`Session.get_context_messages` wholesale, so upstream changes to the original
method are silently lost. Upstream added slash-message exclusion
(`metadata.source == "slash"` filtered from LLM context); the hook now
mirrors it. On every rebase, diff upstream's `get_context_messages` and
re-sync the hook (`tests/test_session_context_excludes_slash.py` catches the
known case).

**Plugin target:** `src/frank_ext/context_hooks.py` (patch the Session class)

---

## Patch 8 — agent_loop.py: on-demand tool schema injection

**Problem:** All tool schemas were loaded into the system prompt upfront (~9K+ tokens
in full mode, ~5.3K in compact before Patch 9). Enormous prefill cost for every turn
even when most tools are never called.

**Change:** Tool schemas are injected into tool results at invocation time, not the
system prompt. Controlled by `get_setting("tool_loading", "on_demand")`.

```python
_tool_loading = get_setting("tool_loading", "on_demand")
if _tool_loading == "on_demand":
    _schema = _section_text(block.tool_type, TOOL_SECTIONS.get(block.tool_type, ""))
    if _schema:
        formatted = f"[Tool reference: `{block.tool_type}`]\n{_schema}\n\n[Result]\n{formatted}"
```

**Plugin target:** `src/frank_ext/agent_hooks.py`

---

## Patch 9 — agent_loop.py: compact mode fix

**Problem:** Old compact mode replaced the entire system prompt with a generic
`"You are an AI assistant with tool access."` — losing Frank's identity. Also included
`_API_AGENT_RULES` (~3,346 tokens of rules unnecessary without RAG).

**Change:** Compact mode now preserves `_AGENT_PREAMBLE` (Frank's identity) and drops
only `_API_AGENT_RULES`.

```python
if compact:
    parts = [
        _AGENT_PREAMBLE,
        f"Available tools: {tool_list}.",
        # _API_AGENT_RULES omitted — 3000+ tokens Frank doesn't need
    ]
```

**Plugin target:** `src/frank_ext/agent_hooks.py`

---

## Patch 10 — chat_routes.py: chat mode thinking disable

**Problem:** Chat mode (quick exchange, no tools) doesn't benefit from Frank's full
reasoning chain. Thinking on in chat mode burns tokens and slows responses.

**Change:** `chat_template_kwargs={"enable_thinking": False}` passed to
`stream_llm_with_fallback` in the chat-mode path only. Agent mode is unchanged
(no kwarg = server default = thinking on via `preserve_thinking`).

**Plugin target:** `src/frank_ext/chat_hooks.py`

---

## Patch 11 — static/js/chat.js: frontend probe timer

**Problem:** Frontend probe timer fired after 10s of prefill silence. Probe ran
against llama-server while it was busy, returned dead status, triggered a 5s
countdown auto-abort that killed connections before Frank could respond.

**Changes:**
- Probe timer: 10s → 45s
- Auto-abort countdown removed; replaced with informational message:
  `'Endpoint slow — still waiting (cancel manually if needed)'`

**Root cause of connection drops:** This was the actual fix. Patch 5 (SSE keepalive)
was applied at the same time but is not confirmed as necessary.

**Plugin target:** Frontend — not part of `frank_ext/`. Stays in `chat.js`.
One-line injection not practical for JS; keep as a documented change.

---

## Patch 12 — src/search/content.py: HTTP error handling

**Problem:** `fetch_webpage_content()` caught `httpx.RequestError` (network errors)
and `RateLimitError` but not `httpx.HTTPStatusError` (4xx/5xx responses). Any URL
returning 404 (e.g. a private GitHub repo linked in chat) crashed the entire request
with a 500.

**Change:** Added `except httpx.HTTPStatusError` before the `RequestError` handler:

```python
except httpx.HTTPStatusError as e:
    error_logger.warning(f"HTTP {e.response.status_code} fetching {url}: {e}")
    return _empty_result(url, f"HTTP {e.response.status_code}: {e}")
```

**PR note:** This is a clean upstream-worthy bug fix. No Frank-specific logic.
Consider opening a PR against `upstream/dev`.

**Plugin target:** None needed — this should be upstreamed, not patched.

**RETIRED 2026-06-11:** upstream shipped the identical fix themselves (#2203,
"catch HTTPStatusError so 403/404 URLs degrade gracefully instead of 500").
The patch was dropped during the upstream/dev rebase; upstream's version is in
`services/search/content.py`. Exactly the outcome the PR note predicted.

---

## Patch 13 — launch-windows.ps1: Tailscale bind host

**Problem:** Default bind host `127.0.0.1` prevents access over Tailscale.

**Change:** `$BindHost` default changed from `"127.0.0.1"` to `"0.0.0.0"`.

**Plugin target:** None — launch script is local config, not subject to upstream
conflicts.

---

## Patch 14 — static/index.html: restore STT settings card (2026-06-10)

**Problem:** Upstream removed the Speech-to-Text card from the AI Defaults
settings tab, but left the full STT stack intact: `services/stt/stt_service.py`,
`routes/stt_routes.py`, `static/js/voiceRecorder.js`, and `initSttSettings()` in
`static/js/settings.js` (which bails silently when the card's IDs are missing).
With `stt_provider` defaulting to `"disabled"` and no UI to change it, the mic
button (the send button morphs into a mic when input is empty — `app.js`
`_updateSendBtnIcon`) could never appear.

**Changes:**
- Restored the STT `admin-card` in `static/index.html`, inserted after the
  hidden TTS card in the AI Defaults tab. IDs match what `initSttSettings()`
  wires: `set-sttEnabledToggle`, `set-sttConfigWrap`, `set-sttProviderSelect`,
  `set-sttModelRow`, `set-sttModelSelect`, `set-sttModelInput`,
  `set-sttLangRow`, `set-sttLangInput`, `set-sttSettingsMsg`.
- Installed `faster-whisper` into `venv` (was in requirements-optional.txt,
  never installed).
- `data/settings.json`: `stt_enabled: true`, `stt_provider: "local"`,
  `stt_model: "small"`.

STT works for every chat backend (Frank, Claude, Gemini, …) — transcription
inserts text into the composer before any model is involved. API-endpoint
providers (`endpoint:<id>`, OpenAI-compatible `/audio/transcriptions`) are
appended to the provider select dynamically; once the CachyOS Whisper service
exists (clip-tool project), switch provider to that endpoint to get
GPU transcription and drop the local CPU model.

**Plugin target:** Frontend HTML — not part of `frank_ext/`. Re-check the card
survives upstream `index.html` changes on rebase; if upstream re-adds its own
STT card, drop this one.

---

## Patch 15 — static/index.html: un-hide TTS settings card (2026-06-11)

**Problem:** The TTS card was hidden (`hidden style="display:none"`) when the
user opted out of read-aloud. The Orpheus-3B TTS service planned for the
CachyOS rig (GPU0 free VRAM, OpenAI-compatible `/v1/audio/speech`) needs the
card visible so the provider can be pointed at that endpoint.

**Change:** Removed the `hidden`/`display:none` attributes from the TTS
`admin-card` in `static/index.html`. `initTtsSettings()` in settings.js was
already wired (the card was kept in DOM precisely so it wouldn't throw).
`tts_provider` stays `"disabled"` in settings until the Orpheus endpoint
exists — un-hiding changes nothing functionally until a provider is chosen.

**Plugin target:** Frontend HTML — same caveat as Patch 14: re-check on
upstream index.html changes during rebase.

---

## Critical — do not modify

```
llama-server flags (on CachyOS, never touch):
  --jinja
  --reasoning-format deepseek
  --chat-template-kwargs '{"preserve_thinking":true}'
  --spec-type draft-mtp --spec-draft-n-max 2
  -c 262144
  --cache-type-k q8_0 --cache-type-v q8_0
  --tensor-split 2,1
  ROCR_VISIBLE_DEVICES=0,1

Thinking control:
  Per-request only via chat_template_kwargs: {"enable_thinking": false}
  Never disabled globally. Never limited. The user has explicitly stated:
  "thinking is NON NEGOTIABLE. You CANT touch it"
```
