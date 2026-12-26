"""Whether a recipe line asks for water from the tap, and for nothing else.

Nobody records tap water in a pantry, or buys it, so "what can I cook" takes it
to be there in any amount and a shopping list leaves it out. That skips every
other check, so the line is read the way ``inventory`` reads any line it calls
``enough``: each word has to be on a closed list, and one that is not
("coconut", "tonic", "pasta", "chestnuts", "reserved") makes it some other
water, or some other food.
"""
from __future__ import annotations

import re
import unicodedata

from . import units

#: What tap water may be before it is used. Not "ice", which is made, or bought
#: by the bag: only "ice water" and "ice-cold water" are water (``_ICED_RE``).
_KINDS = frozenset({
    "tap", "plain", "cold", "cool", "cooled", "warm", "lukewarm", "tepid",
    "hot", "hand", "boiling", "boiled", "simmering", "iced", "freshly", "just",
    "recently", "very", "room", "temperature", "temp",
})
#: Words of an amount, whichever and however many: any amount is there.
_AMOUNTS = frozenset({
    "a", "an", "of", "the", "one", "two", "three", "four", "five", "six",
    "seven", "eight", "nine", "ten", "twelve", "half", "quarter", "third",
    "few", "couple", "some", "little", "bit", "more", "extra", "additional",
    "another", "plenty", "enough", "splash", "splashes", "drizzle", "drop",
    "drops", "glass", "mug", "level", "heaped", "scant", "generous", "small",
    "large", "big", "about", "around", "approximately", "approx", "roughly",
    "at", "least", "up", "to", "and", "plus", "or", "x", "degrees", "c", "f",
})
_ASIDES = frozenset({
    "as", "if", "when", "needed", "required", "necessary", "desired",
    "divided", "optional",
})
#: What is done with the water, behind "for" or "to" and nowhere else.
_USES = frozenset({
    "boil", "boiling", "cook", "cooking", "steam", "steaming", "poach",
    "poaching", "blanch", "blanching", "simmer", "simmering", "soak",
    "soaking", "brush", "brushing", "seal", "sealing", "knead", "kneading",
    "mix", "mixing", "blend", "blending", "thin", "thinning", "loosen",
    "loosening", "cover", "deglaze", "deglazing", "dissolve", "dilute",
    "rinse", "rinsing", "sprinkle", "sprinkling", "bind", "adjust", "top",
    "fill", "up", "pan", "pot", "slurry", "consistency", "it", "them",
})
#: Foods it may be for, and only as "for the pasta": "water to cook lentils"
#: and "water for cooking, rice" are lines that also ask for the food.
_FOODS = frozenset({
    "pasta", "rice", "noodles", "potatoes", "eggs", "vegetables", "beans",
    "lentils", "yeast",
})
#: What the cook has made, or "the" would not be there: "to thin the sauce".
_MADE = frozenset({"dough", "batter", "sauce", "gravy", "paste", "pastry"})
_ICED_RE = re.compile(r"\bice[ -](?=(?:cold )?water\b)", re.IGNORECASE)
_WORD_RE = re.compile(r"[a-z]+")
_PUNCTUATION_RE = re.compile(r"[\s\d,.;:()/~°'’\"–—-]+")
_TOKEN_RE = re.compile(r"[a-z]+|\d+|[^\sa-z\d]")


def _tokens(text: str) -> list[str] | None:
    """The words, numbers and punctuation marks of `text`; None when it holds
    a character that is none of them."""
    plain = "".join(
        " 0 " if ch.isnumeric() else "," if ch in "\r\n" else ch
        for ch in text.lower())
    plain = "".join(ch for ch in unicodedata.normalize("NFKD", plain)
                    if not unicodedata.combining(ch))
    plain = plain.replace("&", " and ").replace("+", " and ")
    if _PUNCTUATION_RE.sub("", _WORD_RE.sub("", plain)):
        return None
    return _TOKEN_RE.findall(plain)


def _measures(word: str) -> bool:
    return word in _AMOUNTS or units.dimension(
        units.canonical_unit(word)) in ("weight", "volume")


def says_no_other(text: str) -> bool:
    """Whether `text`, written beside or behind the water, leaves it that.

    Once it says what the water is for, a number, or a food that is not "for
    the pasta", is something else the line asks for. What cannot be told is
    not taken for water: an extra line on a list costs nothing."""
    tokens = _tokens(text)
    return tokens is not None and _no_other(tokens)


def _no_other(tokens: list[str]) -> bool:
    purpose = None              # the tokens since the first "for" or "to"
    for token in tokens:
        word = token.isalpha()
        if purpose is None:
            if token in ("for", "to"):
                purpose = [token]
            elif word and not (token in _KINDS or token in _ASIDES
                               or _measures(token)):
                return False
            continue
        if token in _FOODS:
            fits = purpose in (["for"], ["for", "the"])
        elif token in _MADE:
            fits = purpose[-1] == "the"
        elif word:
            fits = token in _USES or token in _KINDS or token in _ASIDES \
                or token in ("for", "to", "the")
        else:
            fits = not token.isdigit()
        if not fits:
            return False
        purpose.append(token)
    return True


def _behind_plain_water(text: str) -> list[str] | None:
    """What `text` says after "500 ml cold water"; None if it does not open
    with plain water."""
    tokens = _tokens(_ICED_RE.sub("iced ", text))
    if not tokens or "water" not in tokens:
        return None
    at = tokens.index("water")
    return tokens[at + 1:] if all(
        token in _KINDS or _measures(token)
        for token in tokens[:at] if token.isalpha()) else None


def is_tap_water(text: str) -> bool:
    """Whether `text` — a whole line, or one side of an "or" — is tap water."""
    behind = _behind_plain_water(text)
    return behind is not None and _no_other(behind)


def is_water_for_more(text: str) -> bool:
    """Whether `text` is water for something, and asks for more than water:
    "500 ml water to boil 200 g pasta". Its amount is not the food's."""
    behind = _behind_plain_water(text) or []
    return bool({"for", "to"} & set(behind)) and not _no_other(behind)
