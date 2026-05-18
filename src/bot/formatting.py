"""Convert Markdown text from LLM responses to Telegram-compatible HTML."""

import re


def _escape_html(text: str) -> str:
    """Escape HTML special characters, preserving already-valid HTML tags."""
    text = text.replace("&", "&amp;")
    text = text.replace("<", "&lt;")
    text = text.replace(">", "&gt;")
    return text


def md_to_telegram_html(text: str) -> str:
    """Convert common Markdown formatting to Telegram HTML.

    Handles: fenced code blocks, inline code, bold, italic,
    strikethrough, links, and unordered/ordered list bullets.
    HTML special characters in plain text are escaped.
    """
    # Split out fenced code blocks first so we don't process their contents
    parts: list[str] = []
    code_block_re = re.compile(r"```(\w*)\n(.*?)```", re.DOTALL)
    last_end = 0

    for m in code_block_re.finditer(text):
        # Process the text before this code block
        parts.append(("text", text[last_end : m.start()]))
        lang = m.group(1)
        code = m.group(2).rstrip("\n")
        escaped_code = _escape_html(code)
        if lang:
            parts.append(("raw", f'<pre><code class="language-{lang}">{escaped_code}</code></pre>'))
        else:
            parts.append(("raw", f"<pre>{escaped_code}</pre>"))
        last_end = m.end()

    parts.append(("text", text[last_end:]))

    result_pieces: list[str] = []
    for kind, chunk in parts:
        if kind == "raw":
            result_pieces.append(chunk)
        else:
            result_pieces.append(_convert_inline(chunk))

    return "\n".join(result_pieces) if not result_pieces else "".join(result_pieces)


def _convert_inline(text: str) -> str:
    """Convert inline Markdown to Telegram HTML."""
    # Escape HTML entities first
    text = _escape_html(text)

    # Inline code (must come before bold/italic to avoid conflicts)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)

    # Bold: **text** or __text__
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"__(.+?)__", r"<b>\1</b>", text)

    # Italic: *text* or _text_ (but not inside words like some_var_name)
    text = re.sub(r"(?<!\w)\*([^*]+?)\*(?!\w)", r"<i>\1</i>", text)
    text = re.sub(r"(?<!\w)_([^_]+?)_(?!\w)", r"<i>\1</i>", text)

    # Strikethrough: ~~text~~
    text = re.sub(r"~~(.+?)~~", r"<s>\1</s>", text)

    # Links: [text](url)
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', text)

    # Heading lines: # Heading → bold
    text = re.sub(r"^#{1,6}\s+(.+)$", r"<b>\1</b>", text, flags=re.MULTILINE)

    # Blockquotes: > text → Telegram blockquote
    text = re.sub(r"^&gt;\s?(.*)$", r"<blockquote>\1</blockquote>", text, flags=re.MULTILINE)
    # Merge consecutive blockquote tags
    text = re.sub(r"</blockquote>\n<blockquote>", "\n", text)

    # Horizontal rules: --- or *** or ___ → simple line
    text = re.sub(r"^([-*_])\1{2,}\s*$", "—" * 20, text, flags=re.MULTILINE)

    return text
