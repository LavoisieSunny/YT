import re

BLOCK = re.compile(
    r"\b(blood|gore|kill|murder|weapon|gun|knife|sex|nude|naked|drug|alcohol|beer|cigarette|horror|scary|"
    r"demon|corpse|suicide|violence)\b",
    re.I,
)
SAFE_SUFFIX = ", child-friendly, bright cheerful colors, friendly smiling characters, no text, no logos"


def check_kids_prompt(p: str) -> str:
    m = BLOCK.search(p)
    if m:
        raise ValueError(f"The word '{m.group(0)}' is not allowed in kids content.")
    return p.strip() + SAFE_SUFFIX
