# Frank Memory Vault — Spec v1.0

Native implementation of the ECE ("Eternal Context Engine") memory layer from
stack spec v2.9, built as a `frank_ext` plugin. Markdown-first memory vault +
session continuity (compaction recovery), riding Odysseus's existing
ChromaDB/EmbeddingClient infrastructure.

**Provenance & ECE genealogy (corrected 2026-06-10):** ECE is KCommander's
project — third party; Niko contributed feedback from the Frank use case. The
original repo was pulled over an env-key leak and re-uploaded as
`KCommader/eternal-context-engine` (fresh history, new features, including a
QMD-style hybrid retrieval pipeline that makes QMD itself redundant). Niko
maintains his own fork of the OLD implementation with Tobi Lütke's QMD hybrid
search merged in: `C:\Users\mizua\clawd\ece-review` (plan:
`clawd\ECE_QMD_INTEGRATION_PLAN.md`), **deployed at `http://127.0.0.1:8765`**
with vault `C:\Users\mizua\clawd\memory` (engine stopped as of 2026-06-10;
ops tooling: `ece_maintenance.ps1`, `update_engine.py`, `ece-status.html`).
License: ECE is AGPL-3.0 + commercial — fine to *run* as a separate service,
do NOT vendor its code into this MIT codebase. What stands from the original
review: no second memory store inside Odysseus, no PyTorch in Odysseus's
venv. This spec is the Odysseus-side integration of the same design ideas on
Odysseus-native infra.

**Relationship to stack spec v2.9:** the spec
(`~/Downloads/local_ai_stack_spec_v29.html` §Migration Path) reserves port
**8765** for ECE and plans to fold the complexity router's Stage 2 classifier
(`bge-small-en-v1.5`) into it as a `/complexity` endpoint. That service
surface is **out of scope here** — this vault is in-process only (Phases 1–3,
no port, no daemon). Revisit `/complexity` at the stack level when the router
goes live. This vault fills ECE's role in the stack; no external engine is
needed or planned.

---

## Goals

1. **Markdown-first storage** — every memory is a human-readable `.md` file
   you can read, edit, and browse in Obsidian. The vector index is a
   disposable, rebuildable artifact. The files are the source of truth.
2. **Session continuity** — Frank survives context compaction and session
   boundaries: a pinned working set, per-session handoff notes, and a
   bootstrap block injected into the agent preamble.
3. **Tiered retention** — cache / short_term / long_term with TTL sweep, so
   session noise doesn't accumulate forever.
4. **Upstream survivability** — exactly **2 new injection lines** in upstream
   files. All logic in `src/frank_ext/memory_hooks.py` (+ `vault.py`). Reuses
   the existing `agent_hooks` and `frank_identity` seams for everything else.

## Non-goals

- No new vector DB (no LanceDB), no new embedding stack (no PyTorch). Reuses
  `MemoryVectorStore` (ChromaDB) + the shared `EmbeddingClient`.
- No second MCP server. The built-in `mcp_servers/memory_server.py` gets vault
  storage for free because it imports the patched `MemoryManager`.
- No LLM-based memory classification in v1 (optional Qwen3-4B fast-path in
  Phase 3+).
- Multi-user vault isolation. Frank deployment is single-user; the `owner`
  field is preserved in frontmatter for upstream compat only.

---

## Architecture

```
                       agent-q-memory\                (FRANK_IDENTITY_DIR)
                       ├─ identity.md / soul.md / user.md / methodology.md
                       │            │ (existing — Patch 2, loaded into preamble)
                       └─ vault\                      (FRANK_VAULT_DIR)
                          ├─ long_term\    *.md       permanent
                          ├─ short_term\   *.md       30-day TTL
                          ├─ cache\        *.md       7-day TTL
                          ├─ handoffs\     *.md       session summaries (90-day TTL)
                          ├─ working_set.md           pinned active context
                          └─ .trash\<date>\           expired/deleted (never hard-delete)

  writes                          reads
  ──────                          ─────
  manage_memory tool ──┐      ┌── frank_identity.build_preamble()
  MCP memory server  ──┼──► VaultMemoryManager ──► .md files (source of truth)
  Obsidian (human)  ───┘      │
                              └─► MemoryVectorStore (ChromaDB index, derived,
                                  rebuildable; shared EmbeddingClient)
```

### Storage backend swap

`MemoryManager` (`src/memory.py`) keeps its public API — `load_all()`,
`load(owner)`, `save(entries)`, `add_entry()`, `increment_uses()`,
`find_duplicates()`, `get_relevant_memories()` — but the persistence layer is
replaced: instead of `data/memory.json`, entries round-trip to vault `.md`
files. Same pattern as Patch 7 (`context_hooks.patch_session`): patch the
class once where it's defined, and every consumer (tool layer, MCP server,
routes) is covered.

`memory.json` is retained read-only as a migration source and emergency
fallback (`FRANK_VAULT_DISABLED=1` reverts to stock behavior).

### Memory file format

One memory per file. YAML frontmatter carries the exact fields of today's
JSON entries (lossless round-trip), plus tier/TTL:

```markdown
---
id: 5f3a9c1e-…              # existing uuid, preserved on import
category: preference        # fact|event|contact|preference (upstream enum)
tier: long_term             # long_term|short_term|cache
source: user                # user|ai_agent|import
owner: niko
created: 2026-06-10T14:22:00
updated: 2026-06-10T14:22:00
expires: null               # ISO date, derived from tier at creation
uses: 3
---
Niko prefers concise replies and wants thinking left ON for agent mode.
```

- Filename: `YYYY-MM-DD--<slug-of-first-words>--<id8>.md`
  (e.g. `2026-06-10--prefers-concise-replies--5f3a9c1e.md`).
- Body is the memory text. `[[wiki-links]]` between memories are allowed and
  ignored by the loader (Obsidian graph candy).
- Writes go through `core/atomic_io.py` (temp file + rename), same guarantees
  as the JSON store.
- Deletes move the file to `vault\.trash\<date>\` — markdown-first means
  nothing is ever silently destroyed.

### Index sync (Chroma stays, becomes disposable)

- On `add/edit/delete` through the manager: index updated inline (existing
  `MemoryVectorStore.add/delete` calls — unchanged call sites).
- On startup + on first `search` after startup: lazy reconcile — walk vault,
  compare `(relpath, mtime, content-hash)` against a small manifest
  (`vault\.index-manifest.json`); re-embed only changed files. This is what
  picks up **human edits made in Obsidian**.
- `rebuild` action: drop the Chroma collection, re-embed the whole vault.
  Index corruption is now a non-event.

### Continuity layer (compaction recovery)

Three pieces:

1. **`working_set.md`** — Frank pins what he's actively working on
   (current task, key paths, decisions in flight). Overwritten via tool
   action, capped at ~800 tokens (hard-truncate on write, warn in result).

2. **Handoffs** — `vault\handoffs\YYYY-MM-DD-HHMM--<slug>.md`. Written by
   Frank at session end or on demand: what was done, what's open, what the
   next session must know. Capped at ~500 tokens each.

3. **Bootstrap block** — `frank_identity.build_preamble()` (Frank-owned file,
   Patch 2/3 seam — **zero new upstream lines**) appends a continuity
   section after the identity files:

   ```
   ## Continuity
   ### Working set (pinned)
   <working_set.md, if non-empty>
   ### Last handoff (<timestamp>)
   <exactly ONE file — the single most recent handoffs\*.md;
    older handoffs are reachable via `search`, never injected>
   ```

   Budget: continuity block capped at ~1,500 tokens total. The arithmetic
   only works with **one** handoff: 800 (working set) + 500 (one handoff)
   + ~100 (headers/timestamps) ≤ 1,500. The handoff count is fixed at 1 by
   design, not configurable — more history belongs in `search`, not the
   preamble. Prefill cost is a first-class concern on this deployment (see
   Patches 8/9) — the cap is not negotiable upward without re-measuring
   prefill latency on the 27B.

   Mid-session recovery: the `bootstrap` tool action returns the same block
   as a tool result, for use after a manual context clear (the stack spec's
   "session-boundary clears" mitigation for the 64K thinking-retention cap).

### Tiering & TTL

| Tier | Dir | TTL | Default for |
|---|---|---|---|
| `long_term` | `vault\long_term\` | permanent | user-stated facts/preferences (`manage_memory add` default) |
| `short_term` | `vault\short_term\` | 30 days | agent-initiated session facts |
| `cache` | `vault\cache\` | 7 days | scratch/noise the agent wants across a few sessions |
| handoffs | `vault\handoffs\` | 90 days | session summaries |

- Tier is selected with an optional extra line on `add` (see tool contract);
  no classifier in v1 — heuristics: `source=user` → `long_term`,
  `source=ai_agent` → `short_term` unless explicitly tiered.
- **Sweep**: on process start + daily (hook into the existing
  `task_scheduler`), move `expires < now` files to `.trash\<date>\` and drop
  their index entries.
- Phase 3+ option: classify tier with Qwen3-4B (port 8001, fast path, ~0
  marginal cost) instead of heuristics. Off by default.

---

## Injection points (the upstream-survivability contract)

**New upstream lines: 2.** Everything else rides existing seams.

| File | Line | What it enables |
|---|---|---|
| `src/memory.py` (end of file) | `# ── FRANK INJECTION POINT (memory_hooks) ──`<br>`from src.frank_ext.memory_hooks import patch_memory_manager; patch_memory_manager(MemoryManager)` | vault storage backend for ALL consumers incl. MCP server |
| `src/ai_interaction.py` (end of file) | `# ── FRANK INJECTION POINT (memory_hooks) ──`<br>`from src.frank_ext.memory_hooks import patch_manage_memory; patch_manage_memory()` | new tool actions (`pin`, `handoff`, `bootstrap`, `rebuild`) |

Seam safety notes:

- `do_manage_memory` is only invoked from inside `ai_interaction.py` itself
  (line ~1803, module-global lookup at call time), so rebinding
  `ai_interaction.do_manage_memory` to a wrapper is safe. The wrapper handles
  the new actions and delegates everything else to the original. **Re-verify
  on each upstream merge** that no new `from src.ai_interaction import
  do_manage_memory` call sites appeared (`grep -rn "import do_manage_memory"`).
- `mcp_servers/memory_server.py` lazy-imports `MemoryManager` from
  `src.memory` inside `_ensure_init()`, after the injection line has run →
  free coverage, no patch needed there.
- Tool docs: the `TOOL_SECTIONS["manage_memory"]` description string in
  `src/agent_loop.py` is updated from `agent_hooks.apply()` (existing Patch
  3/8/9 injection) — dict mutation, zero new upstream lines.
- Preamble: `src/frank_identity.py` is Frank-owned (not upstream) — extended
  directly, zero injection lines.

New frank_ext modules:

```
src/frank_ext/
  memory_hooks.py    ← patch_memory_manager(), patch_manage_memory()
  vault.py           ← VaultStore: file I/O, frontmatter, manifest, sweep,
                       continuity block builder (imported by memory_hooks
                       and frank_identity)
```

Config (env vars, all optional):

```
FRANK_VAULT_DIR       default: %FRANK_IDENTITY_DIR%\vault
FRANK_VAULT_DISABLED  set 1 → stock memory.json behavior (kill switch)
FRANK_BOOTSTRAP_BUDGET default 1500 (tokens, continuity block cap)
```

---

## Tool contract (agent-facing)

`manage_memory` keeps its line-protocol. Existing actions unchanged:

```
list | add | edit | delete | search        (upstream semantics preserved)
add:  line 2 = text, line 3 = category, [NEW] line 4 = tier
```

New actions (handled by the wrapper, invisible to upstream):

```
pin        line 2+ = markdown        → overwrite vault\working_set.md
handoff    line 2+ = markdown        → write vault\handoffs\<ts>--<slug>.md
bootstrap  (no args)                 → return the continuity block
rebuild    (no args)                 → drop + re-embed the Chroma index
```

Preamble guidance added via `TOOL_SECTIONS` (compact — prefill budget):
*"Before ending a work session or when asked to wrap up, write a `handoff`.
Keep `pin` updated with the active task. After a context clear, call
`bootstrap`."*

---

## Migration (one-time, scripted: `python -m src.frank_ext.vault --migrate`)

1. **`data/memory.json`** → one `.md` per entry in `vault\long_term\`
   (all existing entries are user-curated → long_term). Original file kept,
   renamed `memory.json.migrated`.
2. **`agent-q-memory\episodic\memories.lance`** — LanceDB store, ~8 small
   fragments. Likely NOT a random experiment: the old ECE implementation was
   LanceDB-based, so this is plausibly Frank-side episodic data from the
   ECE×QMD deployment era. Review it against `clawd\ece-review` before
   touching; export anything worth keeping to vault files; only then retire
   the `episodic\` dir. LanceDB is not a dependency of this design — read it
   with a throwaway `pip install pylance` in a scratch venv, not Odysseus's.
3. **Chroma**: `rebuild` (the `odysseus_memories` collection is repopulated
   from the vault; old ids preserved, so nothing else changes).
4. Open `agent-q-memory\vault\` as an Obsidian vault root (NOT
   `agent-q-memory\` itself — `keys.env` and `*.json` configs live there and
   don't belong in a notes UI).

## Verification

1. Unit: frontmatter round-trip (json entry → file → entry, field-identical);
   TTL sweep moves-not-deletes; truncation caps enforced.
2. `pytest tests/` — upstream memory tests must still pass with the patch
   active (public API unchanged) AND with `FRANK_VAULT_DISABLED=1`.
3. End-to-end: agent session → "remember X" → file appears in `long_term\` →
   edit the file by hand → `search` returns the edited text (lazy reconcile
   works) → `handoff` → new session → preamble contains the handoff.
4. Prefill check: measure agent-mode prefill latency on the 27B before/after
   the continuity block, confirm the 1,500-token cap holds.

## Phases

| Phase | Scope | Depends on |
|---|---|---|
| 1 | `vault.py` + `patch_memory_manager` + migration + rebuild | — |
| 2 | continuity: `pin`/`handoff`/`bootstrap` + preamble block | 1 |
| 3 | TTL sweep + tier heuristics (+ optional 4B classifier, off) | 1 |

All three phases are pure frank_ext + 2 injection lines. This vault **is** the
memory layer — no external ECE engine needed or planned.

## Risks / open questions

- **Upstream churn in `do_manage_memory`** — the wrapper delegates to the
  original for stock actions, so signature drift breaks loudly, not silently.
  Acceptable; covered by the merge checklist in FRANK_PATCHES.md.
- **Vault scale** — file-per-memory walks are O(n) on reconcile. Fine to
  ~5–10K memories; manifest hashing keeps re-embeds incremental. Not a
  concern at current volume (memory.json is small).
- **Concurrent writers** (web UI + MCP server processes) — same exposure as
  today's memory.json, mitigated the same way (atomic_io rename). Per-file
  granularity actually shrinks the conflict window vs one big JSON.
- **Obsidian edits to frontmatter** — a malformed file is skipped with a
  logged warning and surfaced in `list` output as `[unparseable]`, never
  crashes the loader.
