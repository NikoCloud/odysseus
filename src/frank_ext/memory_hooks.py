"""Frank Memory Vault — MemoryManager monkey-patch.

Phase 1: patch_memory_manager()
  Replaces MemoryManager's JSON persistence (data/memory.json) with the vault
  markdown backend. All consumers (tool layer, MCP server, routes) are covered
  by patching the class once where it's defined.

Phase 2 (stub): patch_manage_memory()
  Will wrap ai_interaction.do_manage_memory to add pin / handoff / bootstrap /
  rebuild actions. Not yet implemented.

Injection lines (src/memory.py end):
  # ── FRANK INJECTION POINT (memory_hooks) ──────────────────────────────────
  from src.frank_ext.memory_hooks import patch_memory_manager
  patch_memory_manager(MemoryManager)

Injection line (src/ai_interaction.py end) — Phase 2:
  # ── FRANK INJECTION POINT (memory_hooks) ──────────────────────────────────
  from src.frank_ext.memory_hooks import patch_manage_memory
  patch_manage_memory()

Kill switch: set FRANK_VAULT_DISABLED=1 to revert to stock memory.json.
"""

import logging
import os
from pathlib import Path
from typing import Dict, List, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from src.frank_ext.vault import VaultStore

logger = logging.getLogger(__name__)

_vault: Optional["VaultStore"] = None


# ---------------------------------------------------------------------------
# Vault singleton
# ---------------------------------------------------------------------------

def _resolve_vault_dir() -> Optional[str]:
    explicit = os.environ.get("FRANK_VAULT_DIR", "").strip()
    if explicit:
        return explicit
    identity_dir = os.environ.get("FRANK_IDENTITY_DIR", "").strip()
    if not identity_dir or identity_dir.lower() in ("", "none"):
        identity_dir = str(Path.home() / "agent-q-memory")
    return os.path.join(identity_dir, "vault")


def _get_vault() -> Optional["VaultStore"]:
    global _vault
    if _vault is not None:
        return _vault
    if os.environ.get("FRANK_VAULT_DISABLED", "").strip() == "1":
        logger.info("vault: disabled via FRANK_VAULT_DISABLED=1")
        return None
    try:
        from src.frank_ext.vault import VaultStore
        vault_dir = _resolve_vault_dir()
        if not vault_dir:
            return None
        _vault = VaultStore(vault_dir)
        logger.info("vault: initialized at %s", vault_dir)
        return _vault
    except Exception as exc:
        logger.error("vault: initialization failed — falling back to JSON: %s", exc)
        return None


# ---------------------------------------------------------------------------
# Phase 1 — patch_memory_manager
# ---------------------------------------------------------------------------

def patch_memory_manager(MemoryManager) -> None:
    """Swap MemoryManager's JSON persistence for the vault markdown backend.

    Called at module load from src/memory.py. Patches the class in-place so
    production instances (those using DATA_DIR) get vault storage.

    Non-production instances (test tmp_paths, scripts with ad-hoc dirs) fall
    through to the original JSON behavior — vault isolation is per instance,
    checked in __init__ against the canonical DATA_DIR.

    No-ops if FRANK_VAULT_DISABLED=1 or the vault cannot be reached.
    """
    vault = _get_vault()
    if vault is None:
        return

    # Determine the production data directory so we can isolate test instances.
    try:
        from src.constants import DATA_DIR as _PROD_DIR
        _prod_abs = os.path.abspath(_PROD_DIR)
    except Exception:
        _prod_abs = None

    _original_init        = MemoryManager.__init__
    _original_load_all    = MemoryManager.load_all
    _original_load        = MemoryManager.load
    _original_save        = MemoryManager.save
    _original_incr_uses   = MemoryManager.increment_uses

    def _init(self, data_dir: str):
        _original_init(self, data_dir)
        # Activate vault only for the canonical production data directory.
        is_prod = _prod_abs and (os.path.abspath(data_dir) == _prod_abs)
        self._vault = vault if is_prod else None

    def _load_all(self) -> List[Dict]:
        if getattr(self, "_vault", None) is not None:
            self._vault.maybe_sweep()       # daily TTL sweep — single stat, negligible
            return self._vault.load_all()
        return _original_load_all(self)

    def _load(self, owner: str = None) -> List[Dict]:
        if getattr(self, "_vault", None) is not None:
            entries = self._vault.load_all()
            if owner is None:
                return entries
            return [e for e in entries if e.get("owner") == owner]
        return _original_load(self, owner)

    def _save(self, entries: List[Dict]) -> None:
        if getattr(self, "_vault", None) is not None:
            self._vault.save_all(entries)
        else:
            _original_save(self, entries)

    def _increment_uses(self, ids: List[str]) -> None:
        if getattr(self, "_vault", None) is not None:
            self._vault.increment_uses(ids)
        else:
            _original_incr_uses(self, ids)

    MemoryManager.__init__       = _init
    MemoryManager.load_all       = _load_all
    MemoryManager.load           = _load
    MemoryManager.save           = _save
    MemoryManager.increment_uses = _increment_uses

    logger.info("vault: MemoryManager patched — vault backend active")

    # Startup sweep — run once synchronously; fast (file-stat + frontmatter read).
    try:
        vault.sweep()
        logger.info("vault: startup TTL sweep complete")
    except Exception as exc:
        logger.warning("vault: startup sweep failed: %s", exc)


# ---------------------------------------------------------------------------
# Phase 2 stub — patch_manage_memory
# ---------------------------------------------------------------------------

def patch_manage_memory() -> None:
    """Wrap ai_interaction.do_manage_memory to add vault continuity actions.

    New actions: pin / handoff / bootstrap / rebuild
    All other actions (list/add/edit/delete/search) delegate to the original.

    Also updates TOOL_SECTIONS["manage_memory"] to advertise the new actions.
    """
    vault = _get_vault()
    if vault is None:
        return

    import src.ai_interaction as _ai_mod

    original = _ai_mod.do_manage_memory
    _valid_tiers = {"long_term", "short_term", "cache"}

    async def _wrapped(
        content: str,
        session_id: Optional[str] = None,
        owner: Optional[str] = None,
    ) -> Dict:
        # Idempotent TOOL_SECTIONS update — deferred to first call so agent_loop is loaded.
        try:
            import sys as _sys
            _al = _sys.modules.get("src.agent_loop")
            if _al and hasattr(_al, "TOOL_SECTIONS"):
                _desc = _al.TOOL_SECTIONS.get("manage_memory", "")
                if "pin" not in _desc:
                    _al.TOOL_SECTIONS["manage_memory"] = _desc.rstrip(".") + (
                        " Continuity actions: "
                        "`pin` (line 2+ = text → update working set), "
                        "`handoff` (line 2+ = text → save session summary), "
                        "`bootstrap` (no args → recover context after clear), "
                        "`rebuild` (no args → re-embed Chroma index from vault)."
                    )
        except Exception as exc:
            logger.warning("vault: TOOL_SECTIONS update failed: %s", exc)

        all_lines = content.strip().split("\n")
        action = all_lines[0].strip().lower() if all_lines else ""

        # ── add with explicit tier (line 4) ──────────────────────────────────
        # Spec: add / line2=text / line3=category / [line4=tier]
        # Only intercept when line 4 is a valid tier — otherwise fall through
        # to the original handler so upstream behaviour is unchanged.
        if (
            action == "add"
            and len(all_lines) >= 4
            and all_lines[3].strip().lower() in _valid_tiers
        ):
            import uuid as _uuid
            text = all_lines[1].strip()
            category = all_lines[2].strip().lower() if all_lines[2].strip() else "fact"
            tier = all_lines[3].strip().lower()
            if not text:
                return {"error": "Memory text cannot be empty"}
            entry: Dict = {
                "id": str(_uuid.uuid4()),
                "text": text,
                "source": "ai_agent",
                "category": category,
                "tier": tier,
                "uses": 0,
            }
            if owner:
                entry["owner"] = owner
            vault.save_entry(entry)
            # Mirror to Chroma if available
            vector = getattr(_ai_mod, "_memory_vector", None)
            if vector and getattr(vector, "healthy", False):
                try:
                    vector.add(entry["id"], text)
                except Exception:
                    pass
            return {
                "action": "add",
                "memory_id": entry["id"],
                "results": f"Memory added [{category}/{tier}]: {text}",
            }

        rest = (all_lines[1] if len(all_lines) > 1 else "").strip()

        if action == "pin":
            if not rest:
                return {"error": "pin requires content on line 2+"}
            _, truncated = vault.write_working_set(rest)
            msg = "Working set pinned."
            if truncated:
                msg += " (truncated to ~800 tokens — content was too long)"
            return {"action": "pin", "results": msg}

        elif action == "handoff":
            if not rest:
                return {"error": "handoff requires content on line 2+"}
            path = vault.write_handoff(rest)
            return {"action": "handoff", "results": f"Handoff saved: {path.name}"}

        elif action == "bootstrap":
            block = vault.build_continuity_block()
            if not block:
                return {"results": "No continuity data yet (no working set or handoffs)."}
            return {"results": block}

        elif action == "rebuild":
            vector = getattr(_ai_mod, "_memory_vector", None)
            if vector is None or not getattr(vector, "healthy", False):
                return {"error": "Chroma vector store not available — nothing to rebuild."}
            memories = vault.load_all()
            vector.rebuild(memories)
            return {
                "action": "rebuild",
                "results": f"Chroma index rebuilt from {len(memories)} vault entries.",
            }

        else:
            return await original(content, session_id=session_id, owner=owner)

    _ai_mod.do_manage_memory = _wrapped
    logger.info("vault: do_manage_memory patched — pin/handoff/bootstrap/rebuild active")
