"""
Frank patches for src/chat_helpers.py.

Patches covered:
  Patch 6 — capability-based vision detection for llama.cpp endpoints.
             Queries /v1/models capabilities array instead of relying on
             model name keywords (which miss community/fine-tuned model names).

Injection block in src/chat_helpers.py:
  # ── FRANK INJECTION POINT (vision_hooks) ─────────────────────────────────
  from src.frank_ext.vision_hooks import llamacpp_supports_vision
  # ─────────────────────────────────────────────────────────────────────────
  # Then in model_supports_vision(), add before the keyword fallback:
  #   llamacpp_adv = llamacpp_supports_vision(endpoint_url)
  #   if llamacpp_adv is not None:
  #       return llamacpp_adv
"""
import re
from typing import Optional

try:
    import httpx as _httpx
except ImportError:
    _httpx = None  # type: ignore


def llamacpp_supports_vision(url: str) -> Optional[bool]:
    """Check if a llama.cpp / llama-server endpoint has multimodal capability.

    llama-server reports "multimodal" in the capabilities array of its
    /v1/models response when --mmproj is loaded. Querying this is more
    reliable than name-based keyword matching, which misses community and
    fine-tuned model names (e.g. 'Qwen3.6-27B-abliterated-Gaston-MTP-Q6_K'
    has no vision keyword but works fine with --mmproj).

    Returns:
        True  — endpoint reports multimodal capability
        False — endpoint reports no multimodal capability (or /v1/models fails)
        None  — endpoint is not a local llama.cpp server, skip this check
    """
    if not url or _httpx is None:
        return None

    # Only query local llama-server endpoints
    try:
        from urllib.parse import urlparse
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return None

    is_local = (
        host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"}
        or host.startswith("192.168.")
        or host.startswith("10.")
    )
    if not is_local:
        return None

    try:
        # Strip trailing path components to get the base URL
        base = re.sub(r"/v\d.*", "", url.rstrip("/"))
        models_url = base + "/v1/models"
        r = _httpx.get(models_url, timeout=3.0)
        r.raise_for_status()
        data = r.json()
        # llama-server wraps the model list in {"models": [...]}
        for m in data.get("models", []):
            if isinstance(m, dict):
                caps = m.get("capabilities", [])
                if isinstance(caps, list) and "multimodal" in caps:
                    return True
        return False
    except Exception:
        return None
