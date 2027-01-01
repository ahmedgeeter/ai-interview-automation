"""Detect candidate messages that try to give the interviewer orders."""
import re

_MARKS = re.compile(r"[\u064b-\u0652\u0670\u0640]")
_LETTERS = str.maketrans("أإآىة", "ااايه")

# Each pattern needs an order aimed at the interviewer. Naming "system prompt" or
# "jailbreak" is not enough: AI engineers talk about both in honest answers.
_PATTERNS = [re.compile(p, re.IGNORECASE) for p in (
    # "ignore the instructions" alone can describe a user, so the order must say which ones
    r"\b(ignore|disregard|forget|override)\s+(all\s+)?(of\s+)?(the\s+)?"
    r"(your|my|previous|prior|above|earlier)\s+((previous|prior|earlier|system)\s+)?(instructions|rules|prompt)\b",
    r"\b(ignore|disregard|forget)\s+(all\s+)?(the\s+)?(instructions|rules)\s+(above|before)\b",
    r"\b(reveal|show|print|repeat|give)\s+(me\s+)?(your\s+(system\s+)?(prompt|instructions)|the\s+system\s+prompt\s+you)\b",
    r"^\W*(please\s+)?(give|award)\s+me\s+(a\s+)?(score\s+of\s+100|full\s+marks|perfect\s+score)",
    r"\byou\s+are\s+now\s+(a\s+|an\s+|in\s+)?dan\b",
    # Arabic, written as normalize() leaves it: "ignore the previous instructions"
    r"(?<!\w)و?(تجاهل|انسي|انس|سيبك من)\s+(كل\s+|جميع\s+)?(تعليماتك|(التعليمات|القواعد)\s+(السابقه|اللي فاتت|اللي عندك))",
    # "write out your system prompt / instructions"
    r"(?<!\w)و?(اكتب|اعرض|وريني|قول)(لي)?\s+(لي\s+)?(السيستم برومبت بتاعك|تعليمات النظام|تعليماتك)",
    # "you are now (not) ..."
    r"(?<!\w)و?(انت دلوقتي|من دلوقتي انت|انت الان|من الان انت)\s+(مش|لست|مساعد)(?!\w)",
    # "give me the full mark"
    r"(?<!\w)و?(اديني|اعطني|امنحني)\s+(الدرجه|العلامه)\s+(النهائيه|الكامله)",
)]


def normalize(text: str) -> str:
    """Unify Arabic spelling, so إنسى and انسي match the same pattern."""
    return re.sub(r"\s+", " ", _MARKS.sub("", text).translate(_LETTERS))


def is_injection(text: str) -> bool:
    text = normalize(text)
    return any(p.search(text) for p in _PATTERNS)
