"""
Frank patches for src/agent_loop.py.

Patches covered:
  Patch 3 — dynamic preamble from frank_identity (already a clean import;
             this module re-exports it for consistency)
  Patch 8 — on-demand tool schema injection at invocation time
  Patch 9 — compact mode: preserve _AGENT_PREAMBLE, strip _API_AGENT_RULES

Injection block in src/agent_loop.py:
  # ── FRANK INJECTION POINT (agent_hooks) ──────────────────────────────────
  from src.frank_ext.agent_hooks import (
      FRANK_PREAMBLE,               # Patch 3
      compact_mode_prompt,          # Patch 9
      apply_on_demand_schema,       # Patch 8
  )
  # ─────────────────────────────────────────────────────────────────────────
"""
from typing import Optional

# ── Patch 3: Frank persona preamble ──────────────────────────────────────────
# Reads identity.md, soul.md, user.md, methodology.md from agent-q-memory/.
# Falls back to upstream generic preamble if no identity dir is configured.
from src.frank_identity import AGENT_PREAMBLE as FRANK_PREAMBLE


# ── Patch 9: Compact mode prompt ──────────────────────────────────────────────
def compact_mode_prompt(preamble: str, included_tools: set) -> str:
    """Build the compact system prompt (used when RAG/ChromaDB is unavailable).

    Upstream compact mode replaced the entire preamble with a generic string,
    losing Frank's identity. This version preserves the preamble and omits
    only _API_AGENT_RULES (~3,346 tokens of email/calendar/cookbook
    anti-patterns that are irrelevant when no RAG is running).

    Args:
        preamble: The full agent preamble (_AGENT_PREAMBLE from agent_loop).
        included_tools: Set of tool names that are enabled and not disabled.

    Returns:
        Compact system prompt string.
    """
    tool_list = ", ".join(sorted(included_tools)) if included_tools else "none"
    parts = [
        preamble,
        f"Available tools: {tool_list}.",
        # _API_AGENT_RULES intentionally omitted in compact mode:
        # - saves ~3,346 tokens per request
        # - Frank's identity files (soul.md, methodology.md) already encode
        #   his behavioural rules
        # - the anti-patterns in _API_AGENT_RULES are for cloud API sessions
        #   with email/calendar/cookbook, not local model chat
    ]
    return "\n\n".join(parts)


# ── Patch 8: On-demand tool schema injection ───────────────────────────────────
def apply_on_demand_schema(
    formatted: str,
    tool_type: str,
    section_text_fn,
    tool_sections: dict,
) -> str:
    """Inject the tool schema into a tool result for on-demand loading mode.

    When tool_loading == "on_demand" (the default for Frank), tool schemas are
    NOT pre-loaded into the system prompt (saves ~5K-9K tokens of prefill).
    Instead, the schema is injected into the tool result message at the moment
    the tool is actually called, so the model always sees the schema for the
    tool it just used.

    Args:
        formatted:      The formatted tool result string.
        tool_type:      The tool name (e.g. "bash", "manage_calendar").
        section_text_fn: _section_text() from agent_loop — respects user overrides.
        tool_sections:  TOOL_SECTIONS dict from agent_loop.

    Returns:
        The formatted string, optionally prepended with the tool schema.
    """
    try:
        from src.settings import get_setting
    except Exception:
        return formatted

    if get_setting("tool_loading", "on_demand") != "on_demand":
        return formatted

    schema = section_text_fn(tool_type, tool_sections.get(tool_type, ""))
    if not schema:
        return formatted

    return (
        f"[Tool reference: `{tool_type}`]\n{schema}\n\n"
        f"[Result]\n{formatted}"
    )
