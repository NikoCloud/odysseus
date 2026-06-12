# src/frank_identity.py
"""Frank patch 2 — persona loader.

Reads Frank's identity files from a directory (default: ~/agent-q-memory/) and
assembles the system-prompt preamble that is injected into every agent turn.

The upstream generic _AGENT_PREAMBLE in agent_loop.py is replaced with the
result of build_preamble() at module load time (see Patch 3 in FRANK_PATCHES.md).

Files loaded (all optional — missing files are silently skipped):
  identity.md   — who Frank is, his capabilities, his relationship with the user
  soul.md       — Frank's values, personality, communication style
  user.md       — persistent facts about the user Frank has accumulated
  methodology.md — Frank's reasoning and work methodology

Environment:
  FRANK_IDENTITY_DIR  — path to the directory containing the above files.
                        Defaults to ~/agent-q-memory/. Set to "" or "none" to
                        disable and fall back to the upstream generic preamble.

Results are cached at import time. Restart the server to pick up file edits.
"""

import logging
import os
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# Files to load, in display order.
_IDENTITY_FILES = [
    ("identity.md", "## Identity"),
    ("soul.md",     "## Soul"),
    ("user.md",     "## User context"),
    ("methodology.md", "## Methodology"),
]

# Upstream fallback — used when no identity directory is configured or all
# files are missing. Matches the original _AGENT_PREAMBLE in agent_loop.py.
_UPSTREAM_PREAMBLE = (
    "You are an AI assistant with tool access. You can run shell commands, "
    "execute Python, search the web, read/write files, create and edit documents, "
    "generate images, manage memories, and more. "
    "To use a tool, write a fenced code block with the tool name as the language tag. "
    "The block executes automatically and you see the output."
)


def _resolve_identity_dir() -> Optional[Path]:
    raw = os.environ.get("FRANK_IDENTITY_DIR", "").strip()
    if raw.lower() in ("", "none", "false", "0"):
        # Check the Agent Q default location as a convenience
        default = Path.home() / "agent-q-memory"
        if default.is_dir():
            return default
        return None
    p = Path(raw).expanduser().resolve()
    return p if p.is_dir() else None


def build_preamble(identity_dir: Optional[Path] = None) -> str:
    """Build the agent preamble from Frank's identity files.

    Returns the upstream generic preamble unchanged when no identity directory
    is found, so this is safe to call in non-Frank deployments.
    """
    d = identity_dir or _resolve_identity_dir()
    if d is None:
        logger.debug("frank_identity: no identity dir found — using upstream preamble")
        return _UPSTREAM_PREAMBLE

    sections = []
    for filename, header in _IDENTITY_FILES:
        fpath = d / filename
        if not fpath.exists():
            continue
        try:
            text = fpath.read_text(encoding="utf-8").strip()
        except Exception as exc:
            logger.warning("frank_identity: could not read %s: %s", fpath, exc)
            continue
        if text:
            sections.append(f"{header}\n{text}")

    if not sections:
        logger.warning("frank_identity: identity dir %s exists but no files loaded — using upstream preamble", d)
        return _UPSTREAM_PREAMBLE

    preamble = "\n\n".join(sections)
    logger.info("frank_identity: loaded %d section(s) from %s", len(sections), d)

    # Append continuity block (Phase 2 — vault working_set + latest handoff).
    # Reads vault files at startup; Frank writes them via pin/handoff tool actions.
    try:
        from src.frank_ext.vault import VaultStore
        from src.frank_ext.memory_hooks import _resolve_vault_dir
        vault_dir = _resolve_vault_dir()
        if vault_dir:
            continuity = VaultStore(vault_dir).build_continuity_block()
            if continuity:
                preamble = preamble + "\n\n" + continuity
                logger.info("frank_identity: continuity block appended (%d chars)", len(continuity))
    except Exception as exc:
        logger.debug("frank_identity: continuity block unavailable: %s", exc)

    return preamble


# Module-level cache — built once at import time.
# agent_loop.py imports AGENT_PREAMBLE from here (Patch 3).
AGENT_PREAMBLE: str = build_preamble()
