"""Words that decide whether a food is safe for somebody, kept on what is bought.

Naming a food drops the variety ("Vietnamese cinnamon" is cinnamon), which is
right for the trolley until the variety is why it was written: "vegan butter"
bought as butter is milk to somebody who may not have any. A line that loses
such a word is listed in its own words, and merged with no other.
"""
from __future__ import annotations

import re

from .units import parse_line

_AVOIDED = (r"(?:added )?(?:dairy|milk|lactose|casein|whey|butter|eggs?|gluten"
            r"|wheat|nuts?|peanuts?|soya?|sesame|fish|shellfish|meat|gelatine?"
            r"|alcohol|sugars?|salt|sodium|fat|carbs?|caffeine)")
#: Counts wherever the line says it, though only "for a vegan version": a line
#: that is too long costs nothing.
_CLAIM_RE = re.compile(
    r"\b(?:vegan|vegetarian|veggie|plant[- ]based|plant|meatless|eggless"
    r"|dairyless|kosher(?! salt)|halal|keto|decaf(?:feinated)?|unsweetened|diabetic"
    r"|(?:un)?pasteuri[sz]ed|gf|df|vg"
    r"|[a-z]+[- ]free(?![- ](?:range|run))|free (?:of|from) [a-z]+"
    rf"|(?:no|non|not|without|low|lower|reduced|zero)[- ]{_AVOIDED})\b")
#: What a food is made of: another allergen, or none, under the same last word.
#: Not behind "for", "to" and "with", where it is another food.
_MADE_OF_RE = re.compile(
    r"\b(?:soya?|oat|almond|coconut|cashew|hazelnut|peanut|pistachio|walnut"
    r"|pecan|macadamia|nut|rice|pea|chickpea|hemp|flax|lupin|tofu|quinoa"
    r"|sesame|goats?|sheeps?|ewes?|buffalo|wheat|rye|barley|spelt|buckwheat"
    r"|corn|egg|fish|prawn|shrimp|crab|lobster|oyster|anchovy|shellfish)\b")
_ASIDE_RE = re.compile(r"\b(?:for|to|with)\b.*", re.DOTALL)
_WORD_RE = re.compile(r"[a-z]+")


def _plain(text: str) -> str:
    return " ".join(re.sub(r"['’]s\b", "s", text.lower())
                    .replace("‑", "-").replace("–", "-").split())


def _words(text: str) -> set[str]:
    return {"soy" if word == "soya" else word.rstrip("s")
            for word in _WORD_RE.findall(_plain(text))}


def _lost(text: str, name: str) -> set[str]:
    """The words of `text` that decide, and that `name` does not have."""
    plain = _plain(text)
    said = (*_CLAIM_RE.findall(plain),
            *_MADE_OF_RE.findall(_ASIDE_RE.sub("", plain)))
    return _words(" ".join(said)) - _words(name)


def in_its_own_words(ing, name: str) -> str | None:
    """What to call the food of the row `ing` when calling it `name` drops a
    word that decides whether it is safe; None when it does not."""
    # (A caller may pass a row that lacks a field or two.)
    line, qualifier, note = (
        str(getattr(ing, field, None) or "").strip()
        for field in ("display", "qualifier", "note"))
    whole = getattr(ing, "free_text", False)
    if line and not whole:
        line = (parse_line(line)["rest"] or line).strip().removeprefix("of ")
    line = line or name
    # A declared free-text line stays whole.
    head = line if whole else re.split(r"[,;(\[]", line)[0].strip()
    # What the row says beside its line, unless the line says it as well.
    if _lost(qualifier, line):
        head = line = f"{qualifier} {line}"
    said = _CLAIM_RE.findall(_plain(note))
    if said and _words(" ".join(said)) - _words(line):
        line = f"{line}, {note}"
    lost = _lost(line, name)
    if not lost:
        return None
    return head if lost <= _words(head) else line
