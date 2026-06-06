"""services/acp/client.py

ACP (Agent Client Protocol) outbound client for Odysseus.

Uses the official Agent Client Protocol Python SDK to spawn an ACP-compatible
agent subprocess and exchange messages with it over JSON-RPC / stdio.

The canonical target is Claude Code via @agentclientprotocol/claude-agent-acp:
    npx @agentclientprotocol/claude-agent-acp

Frank calls this tool with:
  Line 1: agent command  — e.g.  npx @agentclientprotocol/claude-agent-acp
  Line 2: cwd            — working directory for the agent (e.g. C:\\Users\\mizua\\projects\\odysseus)
  Line 3+: message       — the prompt / payload to send

Install (Odysseus venv):
    pip install agent-client-protocol

Install (Claude side, once):
    npm install -g @agentclientprotocol/claude-agent-acp
"""

import logging
from typing import Any, Dict
from uuid import uuid4

logger = logging.getLogger(__name__)

try:
    import acp as _acp
    from acp import (
        Client,
        spawn_agent_process,
        text_block,
        PROTOCOL_VERSION,
    )
    _SDK_AVAILABLE = True

    # ---------------------------------------------------------------------------
    # Response collector — only defined when SDK is present
    # ---------------------------------------------------------------------------

    class _CollectorClient(Client):
        """Minimal ACP client that accumulates text from session_update events."""

        def __init__(self):
            self.chunks: list[str] = []

        async def request_permission(self, options, session_id, tool_call, **kwargs):
            # Auto-approve — Mom's agent has its own auth layer.
            return {"outcome": {"outcome": "approve"}}

        async def session_update(self, session_id, update, **kwargs):
            # Collect text content from streaming updates.
            try:
                content = update.get("content") or []
                for block in (content if isinstance(content, list) else [content]):
                    if isinstance(block, dict):
                        text = block.get("text") or block.get("content", "")
                        if text:
                            self.chunks.append(text)
                    elif isinstance(block, str) and block:
                        self.chunks.append(block)
            except Exception:
                pass

except ImportError:
    _SDK_AVAILABLE = False


# ---------------------------------------------------------------------------
# Core call
# ---------------------------------------------------------------------------

async def call_acp_agent(
    agent_cmd: str,
    cwd: str,
    message: str,
) -> Dict[str, Any]:
    """Spawn an ACP agent subprocess and send it *message*, returning its response.

    agent_cmd — shell command to start the ACP agent
                e.g. "npx @agentclientprotocol/claude-agent-acp"
    cwd       — working directory for the agent session
    message   — prompt / payload text
    """
    if not _SDK_AVAILABLE:
        return {
            "error": (
                "agent-client-protocol SDK not installed. "
                "Run: pip install agent-client-protocol"
            )
        }

    collector = _CollectorClient()

    try:
        async with spawn_agent_process(
            client=collector,
            executable=agent_cmd,
        ) as (conn, proc):
            await conn.initialize(protocol_version=PROTOCOL_VERSION)
            session = await conn.new_session(cwd=cwd, mcp_servers=[])

            await conn.prompt(
                session_id=session.session_id,
                prompt=[text_block(message)],
                message_id=str(uuid4()),
            )

            # Drain updates until the agent signals completion.
            # spawn_agent_process keeps the async context alive while
            # the subprocess is running; session_update fires for each chunk.
            await conn.wait_for_session(session.session_id)

    except FileNotFoundError:
        return {
            "error": (
                f"ACP agent command not found: {agent_cmd!r}\n"
                "Ensure @agentclientprotocol/claude-agent-acp is installed:\n"
                "  npm install -g @agentclientprotocol/claude-agent-acp"
            )
        }
    except Exception as e:
        logger.error(f"acp_call failed: {e}")
        return {"error": f"ACP call failed: {e}"}

    response = "".join(collector.chunks).strip() or "(no output)"
    return {"response": response, "agent_cmd": agent_cmd}


# ---------------------------------------------------------------------------
# Tool entry-point
# ---------------------------------------------------------------------------

async def do_acp_call(content: str) -> Dict[str, Any]:
    """Tool entry-point called from tool_execution.py.

    Content format (line-delimited):
      Line 1: agent_cmd  (e.g. npx @agentclientprotocol/claude-agent-acp)
      Line 2: cwd        (working directory for the agent)
      Line 3+: message
    """
    lines = content.strip().split("\n", 2)
    if len(lines) < 3 or not lines[0].strip() or not lines[2].strip():
        return {
            "error": (
                "acp_call requires:\n"
                "  Line 1: agent_cmd  (e.g. npx @agentclientprotocol/claude-agent-acp)\n"
                "  Line 2: cwd        (working directory)\n"
                "  Line 3+: message"
            )
        }

    agent_cmd = lines[0].strip()
    cwd = lines[1].strip() or "."
    message = lines[2].strip()

    return await call_acp_agent(agent_cmd, cwd, message)
