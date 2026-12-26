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
#: What the water is for, behind "for" or "to" and nowhere else: "water,
#: pasta" is two things to buy, "water for the pasta" is one that is not.
_PURPOSES = frozenset({
    "boil", "boiling", "cook", "cooking", "steam", "steaming", "poach",
    "poaching", "blanch", "blanching", "simmer", "simmering", "soak",
    "soaking", "brush", "brushing", "seal", "sealing", "knead", "kneading",
    "mix", "mixing", "blend", "blending", "thin", "thinning", "loosen",
    "loosening", "cover", "deglaze", "deglazing", "dissolve", "dilute",
    "rinse", "rinsing", "sprinkle", "sprinkling", "bind", "adjust", "top",
    "fill", "pasta", "rice", "noodles", "potatoes", "eggs", "vegetables",
    "beans", "lentils", "yeast", "dough", "batter", "sauce", "gravy", "paste",
    "slurry", "pan", "pot", "pastry", "consistency", "it", "them",
})
_ICED_RE = re.compile(r"\bice[ -](?=(?:cold )?water\b)", re.IGNORECASE)
_WORD_RE = re.compile(r"[a-z]+")
_PUNCTUATION_RE = re.compile(r"[\s\d,.;:()/~°'’\"–—-]+")


def _words(text: str) -> list[str] | None:
    """The words of `text`, its numbers and punctuation dropped; None when it
    holds a character that is neither."""
    plain = "".join(
        " 0 " if ch.isnumeric() else ch for ch in text.lower())
    plain = "".join(ch for ch in unicodedata.normalize("NFKD", plain)
                    if not unicodedata.combining(ch))
    plain = plain.replace("&", " and ").replace("+", " and ")
    if _PUNCTUATION_RE.sub("", _WORD_RE.sub("", plain)):
        return None
    return _WORD_RE.findall(plain)


def _measures(word: str) -> bool:
    return word in _AMOUNTS or units.dimension(
        units.canonical_unit(word)) in ("weight", "volume")


def says_no_other(text: str) -> bool:
    """Whether `text`, written beside or behind the water, leaves it that."""
    words = _words(text)
    if words is None:
        return False
    behind = False
    for word in words:
        if word in ("for", "to"):
            behind = True
        elif behind and word in ("and", "plus", "or"):
            return False        # a second thing it is for, or to buy
        elif not (word in _KINDS or word in _ASIDES or _measures(word)
                  or behind and word in _PURPOSES):
            return False
    return True


def is_tap_water(text: str) -> bool:
    """Whether `text` — a whole line, or one side of an "or" — is tap water."""
    words = _words(_ICED_RE.sub("iced ", text))
    if not words or "water" not in words:
        return False
    at = words.index("water")
    return all(word in _KINDS or _measures(word) for word in words[:at]) \
        and says_no_other(" ".join(words[at + 1:]))
