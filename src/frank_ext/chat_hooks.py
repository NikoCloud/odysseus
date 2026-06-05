"""
Frank patches for routes/chat_routes.py.

Patches covered:
  Patch 10 — disable thinking in chat mode via chat_template_kwargs.

Background:
  Chat mode is for quick exchanges, not deep reasoning. Thinking on in
  chat mode burns tokens and slows responses with no benefit. Agent mode
  keeps thinking enabled (no kwarg = server default via preserve_thinking).

  The _is_llamacpp_url check happens inside stream_llm, so this kwarg is
  a no-op for cloud endpoints — they ignore unknown fields.

Injection block in routes/chat_routes.py (chat mode stream call):
  # ── FRANK INJECTION POINT (chat_hooks) ───────────────────────────────────
  from src.frank_ext.chat_hooks import chat_mode_thinking_kwargs as _fctk
  # ─────────────────────────────────────────────────────────────────────────
  # Then in the chat-mode stream_llm_with_fallback call:
  #   chat_template_kwargs=_fctk(),
"""


def chat_mode_thinking_kwargs() -> dict:
    """Return chat_template_kwargs to disable thinking in chat mode.

    Returns {"enable_thinking": False} — passed to llama-server only for
    local llama.cpp endpoints (stream_llm gates on _is_llamacpp_url).

    Agent mode MUST NOT use this — pass no chat_template_kwargs there so
    the server default (thinking enabled via --preserve_thinking) applies.
    """
    return {"enable_thinking": False}
