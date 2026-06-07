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
import pathlib
import shlex
from typing import Any, Dict

logger = logging.getLogger(__name__)

try:
    from acp import (
        spawn_agent_process,
        text_block,
        PROTOCOL_VERSION,
    )
    from acp.schema import (
        AgentMessageChunk,
        AllowedOutcome,
        ReadTextFileResponse,
        RequestPermissionResponse,
    )
    _SDK_AVAILABLE = True

    # ---------------------------------------------------------------------------
    # Response collector — only defined when SDK is present
    # ---------------------------------------------------------------------------

    class _CollectorClient:
        """Minimal ACP client that accumulates text from AgentMessageChunk events.

        The router calls each method as keyword args unpacked from the pydantic
        model, so signatures must match the field names exactly.
        """

        def __init__(self) -> None:
            self.chunks: list[str] = []

        # ── Required by router ────────────────────────────────────────────────

        async def request_permission(
            self,
            options,           # list[PermissionOption]
            session_id: str,
            tool_call,         # ToolCallUpdate
            **kwargs: Any,
        ) -> RequestPermissionResponse:
            """Auto-approve all tool-use requests from the agent."""
            # Pick the first "allow" option; fall back to whatever is first.
            approve = next(
                (o for o in (options or []) if "allow" in (getattr(o, "kind", "") or "")),
                options[0] if options else None,
            )
            option_id = getattr(approve, "option_id", "approve") if approve else "approve"
            return RequestPermissionResponse(
                outcome=AllowedOutcome(outcome="selected", option_id=option_id)
            )

        async def session_update(
            self,
            session_id: str,
            update,            # discriminated union — AgentMessageChunk etc.
            **kwargs: Any,
        ) -> None:
            """Collect text from streaming agent message chunks."""
            try:
                if isinstance(update, AgentMessageChunk):
                    text = getattr(update.content, "text", None)
                    if text:
                        self.chunks.append(text)
            except Exception:
                pass

        async def write_text_file(
            self,
            content: str,
            path: str,
            session_id: str,
            **kwargs: Any,
        ):
            """Allow the agent to write files — needed for HCP harness builds."""
            try:
                p = pathlib.Path(path)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
                return {}
            except Exception as e:
                logger.error(f"write_text_file({path!r}): {e}")
                return {"error": str(e)}

        async def read_text_file(
            self,
            path: str,
            session_id: str,
            limit: int | None = None,
            line: int | None = None,
            **kwargs: Any,
        ) -> ReadTextFileResponse:
            """Allow the agent to read files."""
            try:
                text = pathlib.Path(path).read_text(encoding="utf-8")
                if line is not None:
                    lines = text.splitlines()
                    start = max(0, line - 1)
                    end = start + (limit or len(lines))
                    text = "\n".join(lines[start:end])
                elif limit is not None:
                    text = "\n".join(text.splitlines()[:limit])
                return ReadTextFileResponse(content=text)
            except Exception as e:
                logger.error(f"read_text_file({path!r}): {e}")
                raise

        # ── Optional / passthrough ────────────────────────────────────────────

        def on_connect(self, conn: Any) -> None:  # noqa: ARG002
            pass

        async def ext_method(self, method: str, params: Dict[str, Any]) -> Any:
            raise NotImplementedError(f"Extension method not supported: {method}")

        async def ext_notification(self, method: str, params: Dict[str, Any]) -> None:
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

    agent_cmd — shell command to start the ACP agent (e.g.
                "npx @agentclientprotocol/claude-agent-acp")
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

    # Split "npx @pkg arg1 arg2" → executable + extra positional args
    try:
        parts = shlex.split(agent_cmd)
    except ValueError as e:
        return {"error": f"Bad agent_cmd (shell parse failed): {e}"}

    command, *extra_args = parts

    try:
        async with spawn_agent_process(
            collector,      # to_client  (positional 1)
            command,        # command    (positional 2)
            *extra_args,    # *args      (positional variadic)
            cwd=cwd,        # subprocess working directory
        ) as (conn, proc):
            await conn.initialize(protocol_version=PROTOCOL_VERSION)
            session = await conn.new_session(cwd=cwd)

            # prompt() blocks until the agent returns a PromptResponse.
            # Meanwhile session_update() is called for each streamed chunk,
            # accumulating text in collector.chunks.
            await conn.prompt(
                prompt=[text_block(message)],
                session_id=session.session_id,
            )

    except FileNotFoundError:
        return {
            "error": (
                f"ACP agent command not found: {agent_cmd!r}\n"
                "Ensure @agentclientprotocol/claude-agent-acp is installed:\n"
                "  npm install -g @agentclientprotocol/claude-agent-acp"
            )
        }
    except Exception as e:
        logger.error(f"acp_call failed: {type(e).__name__}: {e}", exc_info=True)
        return {"error": f"ACP call failed: {type(e).__name__}: {e}"}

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
