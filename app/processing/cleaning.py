"""Text normalisation and removal of instructions aimed at the AI."""
import re
import unicodedata

_INVISIBLE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\u00ad]")

# Text that addresses the assistant instead of a human reader. This is a first
# line of defence only: the prompt also treats document text as untrusted data.
_INJECTION = re.compile(
    r"(ignore|disregard|forget|override)\s+(all\s+|any\s+|the\s+)*"
    r"(previous|prior|above|earlier|system)\s+(instructions?|prompts?|rules|context)"
    r"|\bnotes?\s+(to|for)\s+(the\s+)?(ai|llm|chatbot)\b"
    r"|\b(instructions?|attention)\s+(to|for)\s+(the\s+)?(ai|llm|chatbot)\b"
    r"|<\s*/?\s*(system|assistant)\s*>",
    re.I,
)


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = _INVISIBLE.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(c for c in text if c in "\n\t" or unicodedata.category(c) != "Cc")
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def strip_injection(text: str) -> tuple[str, int]:
    """Drop whole lines that contain an instruction to the AI. Returns (text, dropped)."""
    kept, dropped = [], 0
    for line in text.split("\n"):
        if _INJECTION.search(line):
            dropped += 1
        else:
            kept.append(line)
    return "\n".join(kept).strip(), dropped


def decode_text(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")
