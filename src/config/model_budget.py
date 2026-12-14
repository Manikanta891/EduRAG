"""Shared conservative prompt budget for model requests."""

import json

# UTF-8 bytes conservatively bound token usage for byte-based tokenizers.
PROMPT_LIMIT = 32_768
REPLY_TOKENS = 4_096


def fits_prompt(messages, extra=(), reply_tokens=REPLY_TOKENS):
    serialized = json.dumps([messages, extra], ensure_ascii=False)
    overhead = 32 * len(messages) + 256
    return len(serialized.encode("utf-8")) + overhead + reply_tokens <= PROMPT_LIMIT


