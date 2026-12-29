"""Rendering safety (FE-08, INV-7): model output and database text are untrusted data.

Streamlit's ``st.markdown`` already escapes raw HTML while ``unsafe_allow_html`` is False; this module adds
the rest: no remote images (tracking pixels), no clickable links, no HTML tags, no LaTeX, no colour directives.
"""

from __future__ import annotations

import re

_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]*)\]\(([^)]*)\)")
_TAG = re.compile(r"</?[A-Za-z][^>]*>")
_DIRECTIVE = re.compile(r":([A-Za-z-]+)\[")
_AUTOLINK = re.compile(r"<(https?://[^>]+)>")


_FRAC = re.compile(r"\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}")
_TEXTCMD = re.compile(r"\\(?:text|mathrm|mathbf|textbf|operatorname)\s*\{([^{}]*)\}")
_MATH_WORDS = {r"\times": "x", r"\cdot": "x", r"\div": "/", r"\left": "", r"\right": "",
               r"\,": " ", r"\;": " ", r"\ ": " ", r"\%": "%", r"\geq": ">=", r"\leq": "<=",
               r"\ge": ">=", r"\le": "<=", r"\neq": "!=", r"\approx": "~"}  # fmt: skip
_DOLLAR_MATH = re.compile(r"\$\$(.+?)\$\$|\$([^$\n]+?)\$", re.DOTALL)


def latex_to_plain(text: str) -> str:
    """Turn simple LaTeX the model may emit (``$\\frac{a}{b}$``) into readable one-line text.

    The screen never renders LaTeX (it is a hidden markup channel), so formulas must read as plain text.
    """

    def plain(expr: str) -> str:
        prev = None
        while prev != expr:  # nested \frac / \text
            prev = expr
            expr = _TEXTCMD.sub(r"\1", expr)
            expr = _FRAC.sub(lambda m: f"({m.group(1).strip()}) / ({m.group(2).strip()})", expr)
        for cmd, repl in _MATH_WORDS.items():
            expr = expr.replace(cmd, repl)
        expr = expr.replace("{", "").replace("}", "")
        return re.sub(r"\s{2,}", " ", expr).strip()

    def maybe(m: re.Match[str]) -> str:
        inner = m.group(1) or m.group(2)
        return plain(inner) if "\\" in inner else m.group(0)  # "$5 and $10" is money, not math

    out = _DOLLAR_MATH.sub(maybe, text)
    if "\\frac" in out or "\\text" in out:  # bare commands without dollar signs
        out = plain(out)
    return out


def safe_markdown(text: str) -> str:
    """Return text that is safe to pass to ``st.markdown`` (plain formatting only)."""
    text = latex_to_plain(text)
    out = _IMAGE.sub(lambda m: m.group(1) or "[image removed]", text)
    out = _LINK.sub(lambda m: f"{m.group(1)} ({_defang(m.group(2))})", out)
    out = _AUTOLINK.sub(lambda m: _defang(m.group(1)), out)
    out = _TAG.sub("", out)
    out = _DIRECTIVE.sub(r"\1[", out)
    return out.replace("$", r"\$")


def _defang(url: str) -> str:
    """Show a URL as inert text: no scheme that a markdown renderer would auto-link."""
    return url.replace("://", "[:]//").replace("javascript:", "javascript[:]")


def fmt_inr(value: str | float | int | None) -> str:
    """Indian digit grouping: 125000 -> ₹1,25,000.00. Strings avoid float rounding (INV-10)."""
    if value is None or value == "":
        return ""
    text = str(value).strip().replace(",", "").lstrip("₹")
    neg = text.startswith("-")
    text = text.lstrip("-")
    if not re.fullmatch(r"\d+(\.\d+)?", text):
        return str(value)
    whole, _, frac = text.partition(".")
    frac = (frac + "00")[:2]
    head, tail = whole[:-3], whole[-3:]
    groups: list[str] = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    grouped = ",".join([*groups, tail]) if groups else tail
    return f"{'-' if neg else ''}₹{grouped}.{frac}"


MONEY_HINTS = (
    "amount",
    "outstanding",
    "paid",
    "invoiced",
    "collected",
    "refunded",
    "balance",
    "fee",
)


def is_money_column(name: str) -> bool:
    low = name.lower()
    return any(h in low for h in MONEY_HINTS) and "status" not in low and "count" not in low
