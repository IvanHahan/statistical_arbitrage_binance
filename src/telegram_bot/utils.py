"""Message-splitting utilities for Telegram's 4096-char limit."""

TELEGRAM_MAX_MESSAGE_LENGTH = 4096


def split_message(
    text: str, max_length: int = TELEGRAM_MAX_MESSAGE_LENGTH
) -> list[str]:
    """Split *text* into chunks each at most *max_length* characters.

    Splits on newlines to preserve line integrity.  Falls back to
    character-level split when a single line exceeds *max_length*.
    """
    if len(text) <= max_length:
        return [text]

    chunks: list[str] = []
    current = ""
    for line in text.splitlines(keepends=True):
        line_len = len(line)
        if line_len > max_length:
            if current:
                chunks.append(current)
                current = ""
            _chunk_long_line(line, max_length, chunks)
        elif len(current) + line_len > max_length:
            chunks.append(current)
            current = line
        else:
            current += line
    if current:
        chunks.append(current)

    return chunks


def _chunk_long_line(line: str, max_length: int, chunks: list[str]) -> None:
    """Split a single line that exceeds *max_length* into multiple chunks."""
    for i in range(0, len(line), max_length):
        chunks.append(line[i : i + max_length])
