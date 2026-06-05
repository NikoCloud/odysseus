"""
Frank patches for src/llm_core.py.

Patches covered:
  Patch 1 — llama.cpp endpoint detection (_is_llamacpp_url)
  Patch 4 — dead-host cooldown + fail threshold + connect timeout
  Patch 5 — SSE keepalive (status: UNCERTAIN — see FRANK_PATCHES.md)

Injection block in src/llm_core.py:
  # ── FRANK INJECTION POINT (llm_hooks) ────────────────────────────────────
  from src.frank_ext.llm_hooks import (
      DEAD_HOST_COOLDOWN, _HOST_FAIL_THRESHOLD,
      is_llamacpp_url_impl as _frank_llc_impl,
      build_stream_timeout as _frank_build_timeout,
      sse_iter_with_keepalive as _frank_sse_iter,
  )
  # ─────────────────────────────────────────────────────────────────────────
"""
import asyncio
import httpx
from urllib.parse import urlparse
from typing import Callable, Optional

# ── Patch 4: Dead-host tuning ─────────────────────────────────────────────────
# Upstream defaults: DEAD_HOST_COOLDOWN = 20.0, _HOST_FAIL_THRESHOLD = 2
# Frank values: shorter lockout + more tolerance for mid-inference slowness.
DEAD_HOST_COOLDOWN = 5.0    # seconds before a cooled host is retried
_HOST_FAIL_THRESHOLD = 4    # consecutive connect failures before cooling

# ── Patch 4: Connect timeout ──────────────────────────────────────────────────
# Upstream default: connect=3.0. llama-server can be slow to accept new
# connections while heavy GPU inference is running. 3s triggered
# ConnectTimeout → dead-host cascade on a fully-alive local server.
_CONNECT_TIMEOUT = 15.0


def build_stream_timeout(timeout: int) -> httpx.Timeout:
    """Build the stream timeout for llm_core.stream_llm.

    Raises connect timeout to _CONNECT_TIMEOUT (Patch 4).
    Drop-in for: httpx.Timeout(connect=3.0, read=float(timeout), write=30.0, pool=5.0)
    """
    return httpx.Timeout(
        connect=_CONNECT_TIMEOUT,
        read=float(timeout),
        write=30.0,
        pool=5.0,
    )


# ── Patch 1: llama.cpp URL detection ─────────────────────────────────────────
def is_llamacpp_url_impl(url: str, is_ollama_fn: Optional[Callable] = None) -> bool:
    """Return True for local llama-server endpoints (non-Ollama local hosts).

    Accepts is_ollama_fn to avoid a circular import with llm_core — pass
    llm_core._is_ollama_native_url when calling from there.

    Used to gate llama.cpp-specific payload keys (top_k, min_p, repeat_penalty,
    dry_*, chat_template_kwargs) so they are never sent to cloud providers that
    reject unknown fields.
    """
    if not url:
        return False
    if is_ollama_fn and is_ollama_fn(url):
        return False
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return (
        host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"}
        or host.startswith("192.168.")
        or host.startswith("10.")
    )


# ── Patch 5: SSE keepalive ────────────────────────────────────────────────────
# STATUS: UNCERTAIN — connection drops were ultimately attributed to the
# frontend probe timer (Patch 11 in chat.js), not to SSE silence.
# Left in place but marked. Remove if confirmed not needed post-merge.
async def sse_iter_with_keepalive(raw_aiter_lines, interval: float = 8.0):
    """Wrap an aiter_lines() iterator with SSE keepalive heartbeats.

    During long prefill phases (27B+ model thinking before first token) the
    stream is silent. iOS/Safari drops SSE connections after ~30s of silence.
    Sending an SSE comment every `interval` seconds keeps the connection alive
    without affecting the client's displayed output.

    Yields:
      - SSE comment lines ': keep-alive\\n\\n' on timeout
      - Original lines from raw_aiter_lines otherwise
    """
    aiter = raw_aiter_lines.__aiter__()
    while True:
        try:
            line = await asyncio.wait_for(aiter.__anext__(), timeout=interval)
        except asyncio.TimeoutError:
            yield ": keep-alive\n\n"
            continue
        except StopAsyncIteration:
            break
        yield line
