"""
Frank patches for core/models.py.

Patches covered:
  Patch 7 — thought preservation: re-inject <think> blocks into assistant
             messages when building context for API calls.

Background:
  clean_thinking_for_save() strips <think> blocks before saving to DB —
  correct, the UI should show only the reply. But get_context_messages()
  was not re-injecting them, so the model never saw its own prior reasoning
  on subsequent turns, defeating --preserve_thinking on llama-server.

  Status: Active but not verified end-to-end. Cannot confirm Frank is
  referencing prior reasoning without a targeted test.

Injection block in core/models.py (at the END of the Session class):
  # ── FRANK INJECTION POINT (context_hooks) ────────────────────────────────
  from src.frank_ext.context_hooks import patch_session; patch_session(Session)
  # ─────────────────────────────────────────────────────────────────────────
"""


def patch_session(Session) -> None:
    """Override Session.get_context_messages to re-inject thinking blocks.

    The original method returns messages as-is from to_dict(). This override
    checks each assistant message for metadata["thinking"] and reconstructs
    the deepseek-style <think>...</think> prefix so llama-server (running with
    --reasoning-format deepseek --chat-template-kwargs preserve_thinking) can
    see its own prior reasoning on subsequent turns.

    Args:
        Session: The Session class from core/models.py.
    """
    def get_context_messages(self):
        """Get messages in format for LLM API with thinking blocks re-injected.

        Mirrors upstream's slash-message exclusion (messages tagged
        metadata.source == "slash" never reach the model) — keep in sync with
        the original get_context_messages in core/models.py on every rebase.
        """
        result = []
        for msg in self.history:
            if (msg.metadata or {}).get("source") == "slash":
                continue
            d = msg.to_dict()
            if (
                d.get("role") == "assistant"
                and isinstance(d.get("content"), str)
                and isinstance(d.get("metadata"), dict)
                and d["metadata"].get("thinking")
            ):
                # Reconstruct full deepseek-style reasoning response so the
                # model sees its own prior thinking on subsequent turns.
                d = {
                    "role": "assistant",
                    "content": (
                        f'<think>\n{d["metadata"]["thinking"]}\n</think>\n'
                        f'{d["content"]}'
                    ),
                }
            result.append(d)
        return result

    Session.get_context_messages = get_context_messages
