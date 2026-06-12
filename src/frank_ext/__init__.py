"""
Frank-specific extensions for Odysseus.

All patches to upstream core files are injected from here.
Each module corresponds to one upstream file. When upstream merges,
re-check injection lines only — logic here is untouched.

See FRANK_PATCHES.md for the full patch inventory and update procedure.

Injection points (one block per upstream file):
  src/llm_core.py       ← llm_hooks.py    (Patches 1, 4, 5)
  src/agent_loop.py     ← agent_hooks.py  (Patches 3, 8, 9)
  src/chat_helpers.py   ← vision_hooks.py (Patch 6)
  core/models.py        ← context_hooks.py (Patch 7)
  routes/chat_routes.py ← chat_hooks.py   (Patch 10)
  src/memory.py         ← memory_hooks.py (Patch 14, Phase 1 — vault backend)
  src/ai_interaction.py ← memory_hooks.py (Patch 14, Phase 2 — continuity actions)
"""
