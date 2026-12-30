import re

STOPWORDS = set("a an and are as at be by do does for from how i if in is it many much my of on or "
                "our should the their to was we what when where which who will with you your".split())


def tokenize(text: str) -> list[str]:
    """Lower-case words plus whole codes, so "SOP-SEC-014" matches as one term."""
    text = text.lower()
    words = re.findall(r"[^\W_]+", text)
    codes = re.findall(r"[^\W_]+(?:-[^\W_]+)+", text)
    return [_singular(w) for w in words + codes if w not in STOPWORDS]


def _singular(w: str) -> str:
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w
