"""What a recipe row asks somebody to buy, by the plain name of its food or not.

Naming a food drops its variety ("Vietnamese cinnamon" is cinnamon), which is
right for the trolley until the variety is why it was written: "vegan butter"
bought as butter is milk to somebody who may not have any. No list holds every
such word. So the plain name is used only when EVERY word it drops is known to
be harmless; otherwise the row is listed in its own words, and merges only with
the same ones. A word that is missing here costs a row, never an allergy.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import NamedTuple

from . import food_resolve, pantry_names, units

#: Words that leave a food the food it was, wherever a row says them. Not here
#: on purpose: raw, dried, smoked, sweet, light, baby, tinned, frozen, hot, fat, unsalted,
#: nor black (black vinegar holds wheat).
_HARMLESS = frozenset("""
    a an the of its their about around approximately approx roughly some each
    extra more few couple half quarter dozen one two three four five six
    heaped heaping level scant generous good

    large medium small big little jumbo thick thin plump long short
    size sized bite thumb even chunky

    cut chopped diced sliced minced crushed grated shredded peeled trimmed
    halved quartered cubed torn beaten sifted sieved mashed zested juiced
    pitted cored seeded deseeded rinsed drained washed divided squeezed picked
    shelled skinned scrubbed stoned hulled stemmed whisked separated snipped
    julienned shaved crumbled flaked deveined defrosted thawed slit cracked
    lengthways lengthwise crossways crosswise diagonally broken bruised packed
    finely roughly coarsely thinly thickly lightly freshly gently very well
    fresh ripe cooked boiled melted softened chilled cold cooled cool warm
    lukewarm warmed boiling room temperature patted dry removed discarded
    reserved into until

    piece chunk strip cube wedge slice round ring floret baton halves matchstick
    length     leaf leaves stalk stem sprig clove head bulb bunch handful knob stick rasher
    sheet pod juice zest rind pinch dash splash drizzle glug
    can tin jar packet pack package bottle carton tub bag box pouch block ball
    tube punnet sachet pot bar

    plain whole fine coarse flaky organic unwaxed quality best
    premium finest standard regular ordinary normal favourite favorite
    red green yellow white brown purple golden pink
    british english american european

    to taste as needed required optional if for at plus serve serving is it
    this use used you your can find buy i we see note tip
    garnish garnishing frying fry greasing grease dusting dust rolling
    sprinkling sprinkle brushing drizzling finishing finish seasoning season
    decorating decorate decoration cooking topping pan top
""".split()) | food_resolve.NATIONALITY_QUALIFIERS

#: ...and the ones that do so for one food only.
_HARMLESS_FOR = {food_resolve.fold(food): frozenset(words.split())
                 for food, words in pantry_names._GRADES.items()}
_HARMLESS_FOR["cheddar cheese"] = _HARMLESS_FOR["cheddar"]
_HARMLESS_FOR["butter"] = frozenset({"salted", "unsalted"})
_HARMLESS_FOR["pea"] = frozenset({"garden"})
_HARMLESS_FOR["peanut butter"] = frozenset({"smooth"})
_HARMLESS_FOR["bacon"] = frozenset({"streaky"})
_HARMLESS_FOR["lentil"] = frozenset({"split"})
_HARMLESS_FOR["salt"] = frozenset({"kosher", "sea", "table", "rock"})
_PHRASE_RE = re.compile(r"\b(?:free[- ](?:range|run)|extra[- ]virgin"
                        r"|flat[- ]leaf|(?:hard|soft)[- ]boiled"
                        r"|(?:for|to) glaz(?:e|ing)"
                        r"|for (?:the |a )?(?:base|batter|crust|dough|dressing"
                        r"|filling|glaze|icing|marinade|pastry|sauce))\b")
#: Join two things. What holds one of these, or of the others here, is no
#: adjective: "butter (not vegan)", never "not vegan butter".
_JOINS = frozenset({"and", "or", "&", "+"})
_BEHIND = frozenset({"made", "from", "in", "with", "without", "containing",
                     "contains", "contain", "may", "on", "using", "not",
                     "no", "for", "to", "at"})
_LENGTHS = frozenset({"cm", "mm", "inch", "inches"})
#: Words, "A2" and "1%" among them, and any sign nobody can read here: it may
#: be a leaf that stands for vegan.
_WORD_RE = re.compile(r"\d+(?:[.,]\d+)?%|\d*[^\W\d_][^\W_]*|[&+%]"
                      r"|[^\w\s!-/:-@\[-`{-~‐-―‘-‟•…′″·°×⁄™®©¿¡«»]")
#: Known to decide. Only looked at when there is no room for every word.
_CLAIM_RE = re.compile(
    r"(?:\S{1,40} ){0,3}(?:vegan|vegetarian|plant|halal|kosher|coeliac|celiac"
    r"|free|allerg\w*|contains?|without|no)\b(?: \S{1,40}){0,2}")
_BRACKET_RE = re.compile(r"[(\[]([^()\[\]]*)[)\]]")
_BREAK_RE = re.compile(r"[,;:()\[\]]|\s[-–—]\s|\n")


#: What a list or Edibl has room for.
_LONGEST = 255


class Asked(NamedTuple):
    #: Its own words, or None when the plain name of its food will do.
    name: str | None
    #: What it may be added up with: whatever has the same key.
    key: str


def _words(text: str) -> list[str]:
    """`text` in words that can be compared; amounts and their units are out."""
    text = re.sub(r"['’`´]s\b", "s", text.casefold())
    # (Without accents, and what joins or styles a sign but shows nothing.)
    text = "".join(c for c in unicodedata.normalize("NFKD", text)
                   if not unicodedata.combining(c)
                   and unicodedata.category(c) != "Cf"
                   and not "\ufe00" <= c <= "\ufe0f")
    text = re.sub(r"\d+\s*°\s*[cf]?\b", " ", text)
    text = re.sub(r"(?<![^\W_])[x×]\s*(?=\d)", " ", text)
    text = re.sub(r"(?<![a-z\d])\d+[\s-]*([a-z]+)\b", lambda m: " " if m[1] in _LENGTHS
                  or units.canonical_unit(m[1]) else f" {m[1]}", text)
    return ["soy" if word in ("soya", "soja") else word
            for word in _WORD_RE.findall(_PHRASE_RE.sub(" ", text))]


def _one(word: str) -> str:
    return food_resolve.singularize(word)


def _kept(words: list[str], food: str) -> list[str]:
    """The words that are not known to leave `food` what it is."""
    graded = _HARMLESS_FOR.get(food_resolve.fold(food), frozenset())
    kind = food_resolve.classification(food) or (
        food_resolve.classification(food.split()[-1]) if food else "")
    # Raw milk is not milk to everybody, and ground almonds are not almonds.
    if kind not in ("dairy", "cheese"):
        graded |= {"raw"}
    if kind in ("spice", "seasoning"):
        graded |= {"ground"}
    left = [word for word in words
            if word in _JOINS or not (
                {word, _one(word)} & _HARMLESS or word in graded)]
    # "Peeled and chopped" joins nothing that is still here; "whole or oat"
    # still offers a choice.
    if set(left) <= _JOINS:
        return []
    while left[0] in _JOINS - {"or"}:
        left = left[1:]
    while left[-1] in _JOINS:
        left = left[:-1]
    return left


def _find(words: list[str], name: list[str]) -> int | None:
    """Where `name` stands in `words`, the last time it does."""
    ones, name = [_one(w) for w in words], [_one(w) for w in name]
    for at in range(len(words) - len(name), -1, -1):
        if name and ones[at:at + len(name)] == name:
            return at
    return None


def _read(head: str) -> tuple[str, list[str]]:
    """The food a phrase is about, and the words about it that count."""
    words = _words(head)
    named = [w for w in words
             if w not in food_resolve.PREPARATION_WORDS and w.isascii()
             and w[0].isalnum()]
    if not named:
        return "", _kept(words, "")
    food, qualifier, how = food_resolve.normalize(" ".join(named))
    if how in ("exact", "alias"):
        return food, _kept([w for w in words if w not in named], food)
    if how != "split":
        # Nothing is dropped but what the lexicon always leaves out.
        return " ".join(named), _kept([w for w in words if w not in named], food)
    # What the food's own name takes up at the end; the rest is dropped.
    end = len(named) - len(qualifier.split())
    before = list(words)
    for word in reversed(named[-end:]):
        del before[len(before) - 1 - before[::-1].index(word)]
    return food, _kept(before, food)


def _goes_in_front(part: str) -> bool:
    words = _words(part)
    return (0 < len(words) <= 3 and not re.search(r"\d", part)
            and not set(words) & (_JOINS | _BEHIND - {"no"}))


def _shortened(food: str, parts: list[str]) -> str:
    """A name for a row whose own words do not fit: the food, and of the rest
    only the words that count. When even they do not fit, the known claims go
    first and the middle of the others goes out."""
    said = [" ".join(kept) for part in parts
            if (kept := _kept(_words(part), food)) and kept != _words(food)]
    text, room = ", ".join(said), _LONGEST - len(food) - 3
    if len(text) > room:
        claims = "; ".join(dict.fromkeys(
            claim for part in said for claim in _CLAIM_RE.findall(part)))
        text = f"{claims[:room * 2 // 3]} … {text}" if claims else text
        half = (room - len(claims[:room * 2 // 3])) // 2
        text = f"{text[:room - half - 1]}…{text[-half:]}"
    return f"{food} ({text})" if food else text


@lru_cache(maxsize=4096)
def _asked(line: str, food: str, aliases: tuple[str, ...], beside: tuple[str, ...],
           prose: bool) -> Asked:
    # A bracket may stand in front of the food or inside its name.
    head, *behind = [" ".join(part.split()) for part in _BREAK_RE.split(
        _BRACKET_RE.sub(" ", line)) if part.strip()] or [food]
    behind = _BRACKET_RE.findall(line) + behind
    plain, about = _read(head)
    # What the caller calls it when it is told nothing else.
    kept = about or plain != food_resolve.match_key(line)
    if food:
        # Known by its own name, by another one, or as the lexicon's.
        words, kept = _words(head), about
        for name in map(_words, (food, *aliases)):
            at = _find(words, name)
            if at is not None:
                kept = _kept(words[:at] + words[at + len(name):], food)
                break
        else:
            if plain != food_resolve.match_key(food):
                kept = _kept(words, food)
                if kept:
                    head, about = f"{head} ({food})", [*about, *_words(food)]
    known = {_one(w) for w in _words(food or plain)}
    front, back = [], []
    # A row says a thing twice when the editor writes its line from its boxes.
    said = _words(line)
    parts, whole = [(part, False) for part in behind], [head, *behind]
    parts += [(part, True) for part in beside]
    for part, again in parts:
        words = _words(part)
        if again and _find(said, words) is not None:
            continue
        if again:
            whole.append(part)
        more = _kept(words, food or plain)
        if not more or not {_one(w) for w in more} - known:
            continue
        kept = True
        about = more + about
        (front if _goes_in_front(part) else back).append(part)
    key = "".join(_one(w) for w in [*about, *plain.split()])
    if not kept and len(line) <= _LONGEST:
        return Asked(None, key)
    if len(front) > 1 and any(map(food_resolve.is_known, front)):
        # "Rice, water, salt" is three things.
        front, back = [], [part for part, _ in parts if part in front + back]
    # "Water, sugar" is no sugar water.
    if prose or plain == "water" and any(
            food_resolve.is_known(food_resolve.match_key(part)) for part in front):
        name = ", ".join([line, *(
            p for p in beside if p in front + back and p not in behind)])
    else:
        name = " ".join([*front, head]).strip()
        name += f" ({', '.join(back)})" if back else ""
    if len(name) > _LONGEST:
        name = _shortened((food or plain)[:_LONGEST // 2] if food
                          or food_resolve.is_known(plain) else "", whole)
    return Asked(name, key)


def asked_for(ing, *, prose: bool = False) -> Asked:
    """How to buy the food of the row `ing`: in its own words when its plain
    name drops one that is not known to be harmless. `prose` keeps the
    author's line whole."""
    # (A caller may pass a row that lacks a field or two.)
    line, qualifier, note = (
        str(getattr(ing, field, None) or "").strip()
        for field in ("display", "qualifier", "note"))
    # A name is one line, whatever the note was.
    qualifier, note = (", ".join(filter(None, map(str.strip, text.splitlines())))
                       for text in (qualifier, note))
    food = getattr(ing, "food", None)
    if line and not prose:
        rest = units.parse_line(line)["rest"].strip()
        # ("1% milk" is not one of anything.)
        line = line if not rest or rest[0] == "%" else rest.removeprefix("of ")
    name = str(getattr(food, "name", None) or "")
    return _asked(line or name, name,
                  tuple(food_resolve.aliases_of(food)) if food else (),
                  tuple(filter(None, (qualifier, note))), prose)


@lru_cache(maxsize=4096)
def _with_its_food(full: str, line: str, name: str) -> str:
    plain, about = _read(name)
    if _read(units.parse_line(line)["rest"])[0] != plain:
        about = _kept(_words(name), "")
    if not {_one(w) for w in about} - {_one(w) for w in _words(full)}:
        return full
    full = ", ".join(filter(None, (full, name)))
    if len(full) > _LONGEST:
        full = _shortened(name[:_LONGEST // 2], [full])
    return full


def line_in_full(ing) -> str:
    """The row's line as written, and behind it what a box beside it says that
    is not known to be harmless: "1 cup butter, vegan". So is its food, when
    that is another one or has such a word: "1 cup butter, vegan butter". What
    is copied from here to a shopping list has only this to go by."""
    line = getattr(ing, "display", None) or ""
    full = line
    if getattr(ing, "note", None) or getattr(ing, "qualifier", None):
        full = asked_for(ing, prose=True).name or line
    name = getattr(getattr(ing, "food", None), "name", None) or ""
    return _with_its_food(full, line, name) if name else full
