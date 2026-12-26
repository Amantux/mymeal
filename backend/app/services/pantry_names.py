"""The plain name of a food, for "what can I cook" and nothing else.

A recipe says "250g strong cheddar" and a shelf says "Pilgrims Choice Mature
Cheddar". Both are cheddar. ``food_resolve`` cannot say so: its canonical names
also decide which Food rows a household gets and what a line is weighed as,
and a word dropped there is dropped for all of them. Here a word is dropped
only to ask whether two names are the same food IN THE PANTRY, on both sides
alike — the line's text and the lot's name go through the same ``plain``.

Every list is closed and most are per food, because the same word is harmless
on one food and another food on the next: white sugar is sugar and white
chocolate is not chocolate; dry wine is wine and dry milk is not milk. A word
that is not listed stays in the name, and the amount is then ``unknown``.
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import NamedTuple

from . import food_resolve

#: Said of any food without making it another one.
_QUALITY_RE = re.compile(
    r"\b(?:(?:good|best|high|top) quality|free range|organic|finest|premium"
    r"|british|pure|real)\b")

#: food -> words of strength, grade, cut or plain colour that leave it that
#: food. Not here on purpose: sweetened, smoked, vegan, reduced-fat, flavoured.
#: Nor "boneless" for thighs or legs: a kilo of them is a third bone.
_GRADES = {
    "olive oil": "extra virgin cold pressed mild light",
    "cheddar": "strong extra mature medium mild sharp vintage white yellow",
    "sugar": "white granulated caster superfine golden",
    "brown sugar": "light dark soft",
    "plain flour": "white",
    "red lentils": "split dried",
    "cocoa powder": "unsweetened natural",
    "milk": "whole full fat semi skimmed skim",
    "yoghurt": "natural",
    "eggs": "hen hens",
    "onions": "brown yellow white cooking",
    "potatoes": "floury waxy white russet maris piper king edward",
    "mushrooms": "button chestnut white brown cremini closed cup",
    "spinach": "baby leaf",
    "parsley": "flat leaf curly",
    "lemons": "unwaxed", "limes": "unwaxed", "oranges": "unwaxed",
    "chicken breasts": "skinless boneless",
    "chicken thighs": "skinless",
    "prawns": "king tiger",
    "chicken stock": "hot", "beef stock": "hot", "vegetable stock": "hot",
    "fish stock": "hot",
    "white wine": "dry", "red wine": "dry",
    "soy sauce": "light",
    "rice": "long grain white",
    "basmati rice": "white", "arborio rice": "risotto",
    "honey": "runny clear set",
    "oats": "rolled porridge",
    "frozen peas": "garden",
    "chilli powder": "hot mild",
    "cumin seeds": "whole",
    # What the plain name means in a shop. (A lot that says "fresh" is held
    # back by ``inventory``.)
    **dict.fromkeys(("spaghetti", "penne", "macaroni", "fusilli", "rigatoni",
                     "linguine", "tagliatelle", "egg noodles", "rice noodles",
                     "breadcrumbs"), "dried"),
}
_GRADED = [(food_resolve.fold(food), food, frozenset(words.split()))
           for food, words in _GRADES.items()]
#: Foods whose plain name means the dried one.
SOLD_DRIED = frozenset(
    food for food, words in _GRADES.items() if words == "dried")
#: How much fat is in it. A line may not care; one that says does.
MILK_FAT = frozenset({"whole", "full", "semi", "skimmed", "skim"})
#: ...or in figures: "5% fat", "80% lean", "2% milk". Not other percentages:
#: "70% cocoa" is another chocolate.
_FAT_RE = re.compile(
    r"(?<![\w.,])(?P<n>\d{1,2}(?:[.,]\d+)?)\s?%"
    r"(?:\s*(?:(?:milk\s?)?fat|(?P<lean>lean))\b|(?=\s+milk\b))"
    r"|(?<=\bmilk )(?P<of>\d(?:[.,]\d+)?)\s?%(?!\s*\w)", re.IGNORECASE)


def without_fat(text: str) -> str:
    """`text` without a percentage of fat, which leaves the food the food."""
    return _FAT_RE.sub(" ", text)


def fat_in(text: str) -> frozenset[float]:
    """The percentages of fat that `text` gives."""
    found = [(float((m["n"] or m["of"]).replace(",", ".")), m["lean"])
             for m in _FAT_RE.finditer(text)]
    return frozenset(round(100 - n if lean else n, 2) for n, lean in found)


#: Two names for one food, whole names only.
_SAME = {
    "all purpose flour": "plain flour",
    "turmeric powder": "turmeric", "cumin powder": "ground cumin",
    "coriander powder": "ground coriander", "ginger powder": "ground ginger",
    "cinnamon powder": "cinnamon", "nutmeg powder": "nutmeg",
    "chicken breast fillets": "chicken breasts",
    "chicken thigh fillets": "chicken thighs",
    **{f"{kind} broth": f"{kind} stock"
       for kind in ("chicken", "beef", "vegetable", "fish")},
}
_MEAT = "beef|lamb|pork|turkey|chicken|veal"
_REWORDED = [(re.compile(pattern), new) for pattern, new in (
    # "Minced lamb" and "ground beef" are the mince, not the joint.
    (rf"\b(?:minced|ground) ({_MEAT})$", r"\1 mince"),
    (r"\b(cheddar|parmesan|feta|mozzarella|halloumi|gruyere|ricotta|mascarpone"
     r"|brie|stilton|gouda|emmental|gorgonzola|pecorino|paneer) cheese$", r"\1"),
    (r"\b(spaghetti|penne|macaroni|fusilli|rigatoni|linguine|tagliatelle)"
     r" pasta$", r"\1"),
    (r"\bbay leaves$", "bay leaf"),
    (r"\b(basil|mint|coriander|parsley) leaves$", r"\1"),
    (r"\byogurt$", "yoghurt"),
    (r"\bpenne rigate$", "penne"),
    (r"\b(?:chillies|chilies|chiles|chillis|chilis)$", "chilli"),
    (r"\b(red|green) (?:chili|chile)$", r"\1 chilli"),
)]


class Plain(NamedTuple):
    name: str
    #: The words of the text that are not in ``name``.
    dropped: frozenset[str]


@lru_cache(maxsize=20_000)
def plain(text: str) -> Plain:
    """`text` — a food's name, with no amount — as the plain name of the food,
    or as it stands when no list here knows it."""
    text = food_resolve.normalize_text(text)
    words = _QUALITY_RE.sub(" ", text).split() or text.split()
    name = " ".join(words)
    for pattern, new in _REWORDED:
        name = pattern.sub(new, name)
    name = _SAME.get(name, name)
    words, whole = name.split(), food_resolve.fold(name)
    for folded, food, grades in _GRADED:
        left = [w for w in words if w not in grades]
        if folded == (whole if len(left) == len(words) else
                      food_resolve.fold(" ".join(left))):
            name = food
            break
    return Plain(name, frozenset(text.split()) - frozenset(name.split()))


def grades_of(name: str) -> frozenset[str]:
    """The harmless words of the food `name` (as ``plain`` returns it)."""
    return frozenset(_GRADES.get(name, "").split())


# --- brands -------------------------------------------------------------------

#: Makers of things named after what they imitate. Without the brand, "Violife
#: Mozzarella" is mozzarella. A brand that opens with one is that maker too:
#: "Violife Foods".
_IMITATORS = frozenset({
    "violife", "quorn", "beyond meat", "beyond", "impossible", "gardein",
    "linda mccartney", "linda mccartneys", "vivera", "heura", "tofurky",
    "this", "daiya", "miyokos", "miyokos creamery", "follow your heart",
    "nush", "alpro", "oatly", "flora", "naturli", "sheese", "applewood vegan",
    "schar", "ener g", "good hemp", "koko", "koko dairy free", "minor figures",
    "rude health", "plenish", "provamel", "califia", "califia farms", "silk",
    "ripple", "ripple foods", "so delicious", "kite hill", "forager", "planet oat",
    "rice dream", "meatless farm", "the meatless farm", "moving mountains",
    "cauldron", "squeaky bean", "field roast", "lightlife", "boca",
    "morningstar", "morningstar farms", "oggs", "just", "just egg", "crackd",
    "earth balance", "country crock", "stork",
    "vitalite", "pure", "clover", "benecol", "elmlea",
    "i cant believe its not butter", "splenda", "canderel", "truvia", "hermesetas",
    "nesquik", "naked glory", "becel", "swerve", "milkadamia", "losalt",
    "lo salt",
})
#: Those that are everyday words, and open other makers' names: only on their
#: own. "Clover" is a spread, "Clover Farms" sells butter.
_ALSO_WORDS = frozenset(
    {"clover", "pure", "just", "this", "silk", "ripple", "beyond"})
#: Words that say what the food is, or is not, whoever wrote them in the brand.
_NOT_A_BRAND = frozenset({
    "vegan", "vegetarian", "veggie", "plant", "based", "dairy", "gluten",
    "free", "diet", "light", "lite", "low", "reduced", "fat", "sugar", "zero",
    "smoked", "sweetened", "unsweetened", "imitation", "alternative",
    "substitute", "style", "flavoured", "flavored", "flavour", "flavor",
    "soya", "soy", "oat",
})
_QUOTES = str.maketrans({"’": "'", "‘": "'", "`": "'"})


def without_brand(name: str, brand) -> str:
    """`name` without `brand` — the product's own brand, as its household
    recorded it — where it stands in the name as whole words; else `name`.

    Not when nothing would be left ("Marmite" by Marmite), and not when the
    brand says something about the food: a word like "vegan", another food's
    name ("Coconut" milk), or a maker of imitations.
    """
    if not isinstance(brand, str) or not brand.strip():
        return name
    told = " ".join(brand.translate(_QUOTES).split())
    words = food_resolve.normalize_text(told.replace("'", "")).split()
    openings = {" ".join(words[:end + 1]) for end in range(len(words))}
    if len(words) > 1:
        openings -= _ALSO_WORDS
    if not words or _NOT_A_BRAND & set(words) or openings & _IMITATORS:
        return name
    left = re.sub(rf"(?<!\w){re.escape(told)}(?:'s)?(?!\w)", " ",
                  " ".join(name.translate(_QUOTES).split()),
                  count=1, flags=re.IGNORECASE)
    left = " ".join(left.split()).strip(" ,-–—:")
    if not any(ch.isalpha() for ch in left):
        return name
    food = food_resolve.match_key(plain(left).name)
    if any(food_resolve.is_known(word) and food_resolve.match_key(word) != food
           for word in [*words, " ".join(words)]):
        return name
    return left


#: "Spaghetti No. 5", "Chickpeas in Water": a size of pasta, and what is poured
#: away. Never "in oil" or "in sauce".
_LABEL_TAIL_RE = re.compile(
    r"\s+(?:no\.? ?\d+|in (?:spring |salted )?(?:water|brine))$", re.IGNORECASE)


def shelf_name(name: str, brand=None) -> str:
    """A lot's name as a food's name: no brand, no fat, no label tail."""
    name = without_fat(without_brand(name, brand)).replace("( )", " ")
    return " ".join(_LABEL_TAIL_RE.sub("", name).split()).strip(" ,") or name
