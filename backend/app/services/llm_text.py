"""Helpers for LangChain message content."""


def content_to_text(content) -> str:
    """Return plain text. Gemini 3 replies are a list of blocks, not a string."""
    if isinstance(content, str):
        return content
    parts = []
    for block in content or []:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type", "text") == "text":
            parts.append(block.get("text", ""))
    return "".join(parts)


def is_control_message(content: str) -> bool:
    """True for human turns that the server wrote, not the candidate."""
    return content.startswith(("Start the interview.", "[SYSTEM EVENT:"))
