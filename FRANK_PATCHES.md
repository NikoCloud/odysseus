# Frank Patches

All Odysseus customizations for the Frank deployment live on the `frank` branch.
This file tracks every addition so they remain reviewable, PR-ready, and easy to
rebase when upstream advances.

---

## Remote setup

```bash
# upstream = pewdiepie-archdaemon/odysseus (read-only pull)
# origin   = your GitHub fork (push target)
git remote add origin https://github.com/<your-username>/odysseus.git
git push -u origin frank
```

To pull upstream changes:
```bash
git fetch upstream
git rebase upstream/dev
# resolve any conflicts, then force-push frank
git push --force-with-lease origin frank
```

---

## Patch index

| # | File(s) | What | PR-ready? |
|---|---------|------|-----------|
| 1 | `src/llm_core.py` | llama.cpp sampler params + `chat_template_kwargs` thinking toggle | Yes |
| 2 | `src/frank_identity.py` *(new)* | Frank persona loader — reads identity files from `~/agent-q-memory/` | Yes |
| 3 | `src/agent_loop.py` | Wire `_AGENT_PREAMBLE` through `frank_identity.py` | Needs identity files to be meaningful upstream |
| 4 | `config/frank.env` *(new)* | Frank-specific env vars (model endpoint, identity dir) | No — local config |

---

## Patch 1 — llm_core.py: llama.cpp sampler params + thinking toggle

**Problem:** Odysseus sends only `temperature`/`max_tokens` to local llama-server.
Qwen3.6-27B on llama.cpp needs:
- `chat_template_kwargs: {"enable_thinking": false}` to suppress thinking on non-agent
  turns (llama-server `--chat-template-kwargs '{"preserve_thinking":true}'` means the
  harness controls per-request whether the model reasons).
- `top_k` / `min_p` — llama.cpp-specific samplers not forwarded by default.
- `repeat_penalty` / `dry_*` — repetition control for Q4-KV-quantized KV cache. Note:
  llama.cpp uses `repeat_penalty`, NOT `repetition_penalty` (the vLLM/HF spelling).

**Design:** Add `_is_llamacpp_url()` detector + optional `chat_template_kwargs` and
`llamacpp_extra` dicts to `stream_llm`, `llm_call`, `llm_call_async`. Injected only for
local endpoints; cloud providers ignore them. Zero behaviour change for any other endpoint.

**PR note:** The `chat_template_kwargs` param is broadly useful for any llama-server
deployment with `--jinja --reasoning-format deepseek`. Suitable for upstream. The DRY
sampler constants are llama.cpp-specific but harmlessly ignored by other servers.

---

## Patch 2 — frank_identity.py (new)

**Problem:** `_AGENT_PREAMBLE` in `agent_loop.py` is a hardcoded generic string.
Frank has a persistent identity defined by files in `~/agent-q-memory/`:
- `identity.md` — who Frank is, his capabilities, his relationship with the user
- `soul.md` — Frank's values, personality, communication style
- `user.md` — persistent facts about the user Frank accumulates over time
- `methodology.md` — Frank's reasoning/work methodology

**Design:** `frank_identity.py` exposes a single function `build_preamble(identity_dir)`
that reads whichever of those files exist, concatenates them with section headers, and
returns the full persona string. Falls back to the upstream generic preamble if no
identity directory is configured, making it safe for non-Frank deployments.

The identity directory is read from `FRANK_IDENTITY_DIR` env var (defaults to
`~/agent-q-memory/` on the same host). Files are read at process start and cached —
they don't hot-reload (restart to pick up edits, same as Agent Q's behaviour).

**PR note:** The function signature and fallback logic are generic enough that anyone
with a custom agent identity could use it. The specific file names (soul.md, etc.) are
Frank-specific defaults but all overridable. Could be upstreamed as a "persona loader"
feature.

---

## Patch 3 — agent_loop.py: dynamic preamble

**Change:** Replace the hardcoded `_AGENT_PREAMBLE` string with a call to
`frank_identity.build_preamble()` at module load time. One line change.

**PR note:** Only upstreamable if Patch 2 is merged first. Otherwise keep on `frank`.

---

## Notes on thinking constraints

**CRITICAL — do not modify:**
- `--reasoning-format deepseek` and `--chat-template-kwargs '{"preserve_thinking":true}'`
  on llama-server are permanent. Never change these.
- Thinking is controlled per-request via `chat_template_kwargs: {"enable_thinking": false}`
  in the request body. The harness can suppress thinking for lightweight turns; it never
  disables it globally.
- Frank's thinking budget / sampler settings when thinking IS active:
  `temp=0.6, top_p=0.95, top_k=20, min_p=0`
- Frank's sampler settings for non-thinking turns:
  `temp=0.7, top_p=0.80, presence_penalty=1.5`
- DRY params (repetition mitigation for Q4-quantized KV cache):
  `repeat_penalty=1.05, dry_multiplier=0.8, dry_base=1.75, dry_allowed_length=2, dry_penalty_last_n=-1`
