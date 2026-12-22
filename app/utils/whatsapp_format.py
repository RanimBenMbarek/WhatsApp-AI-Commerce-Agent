import re

# WhatsApp shows Markdown's double markers and headings literally.
HEADING = re.compile(r"^[ \t]*#{1,6}[ \t]+(.+?)[ \t#]*$", re.MULTILINE)
DOUBLE_BOLD = re.compile(r"\*\*([^\n*]+?)\*\*")
DOUBLE_ITALIC = re.compile(r"__([^\n_]+?)__")


def to_whatsapp_text(text: str) -> str:
    """Convert the Markdown the model sometimes writes to WhatsApp formatting."""

    text = HEADING.sub(lambda match: f"*{match.group(1).strip('*').strip()}*", text)
    text = DOUBLE_BOLD.sub(r"*\1*", text)
    return DOUBLE_ITALIC.sub(r"_\1_", text)
