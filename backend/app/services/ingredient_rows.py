"""Ingredient rows that a client sends back with less than they held.

An ingredient list is replaced as a whole. A client that knows only the lines
(an assistant, Home Assistant) sends `{"display": ...}`, and what stood beside
the line went with every save: the note "with peanuts" on "1 cup rice", and
with it "contains peanuts" (#137). So a row is given back what its request does
not mention, from the old row it stands for.

Four rules hold it together. A field that IS sent counts, an empty one too:
that is how something is removed. A row that sends every field, as the editor
does, is not touched. Nothing is guessed: when two old rows could be meant and
it matters which, `Unclear` is raised and the caller saves nothing. And what was
said about one food is not said about another: "dairy-free" on milk does not
stay when the line says cheddar, "with peanuts" does.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from typing import Callable, NamedTuple

from . import food_resolve, units

#: What a row can hold beside its line. (A food also has its id.)
_BESIDE = ("note", "qualifier", "food", "refRecipeId")
#: What a row may be sent with: these, and what the API itself answers. Another
#: name would do nothing, and nobody would know ("variety" is `qualifier`).
_KNOWN = frozenset(_BESIDE) | frozenset("""
    id display section freeText position quantity unit unitId foodId refRecipe
    refRecipeName stored amountText unitText restText altText optional unmeasured
    componentAmountUnclear
""".split())
#: What `recipes._set_ingredients` stores of a line.
_LONGEST = 1000
#: ...and how many of them. (Not worth reading more than can be kept.)
_MOST = 200
#: Count makings of a linked recipe, and are no part of its name.
_BATCHES = frozenset({"batch", "unit", "portion", "serving", "recipe"})
_JOINS = frozenset({"and", "or", "with", "without"})
#: Says what is NOT in a food, or for whom it is. English, with the words a
#: German or French recipe has for the same. (The panel reads only English.)
#: Something in a list of what is not there: up to two words, but neither what
#: goes on after the list ("without nuts but with soy") nor how it is prepared.
_LISTED = r"""(?:(?:(?!(?:and|or|nor|but|with|may|might|can|contains?|has|is|are|if|unless
      |except|for|from|in|on|to|as|please|und|oder|noch|aber|mit|et|ou|ni|mais|avec)\b)
      (?!\w*(?:[^e\W]ed|ly)\b)\w+)(?:[-\ ](?=\w)|\b)){1,2}(?<![-\ ])"""
_NEXT = r"\ ?(?:\b(?:and|or|nor|und|oder|noch|et|ou|ni)\b|[&/])\ ?"
#: "peanuts or almonds", "gluten, nuts and soy": all of it is denied. (Counted,
#: or a long text would take long: each "no" in it looks for the end of its list.)
_MORE = rf"(?:(?:,\ ?{_LISTED}){{0,15}},?{_NEXT}{_LISTED}){{0,15}}"
_CLAIM_RE = re.compile(rf"""
    \b(?:(?:free\ (?:of|from)|(?:contains?\ (?:no|keine?)|without|ohne|sans)(?:\ added)?)\ {_LISTED}{_MORE}
    | (?:no|keine?)\ (?:added\ )?(?:tree\ )?\w+(?:\ added)?{_MORE}
    | (?:(?!(?:not|non|nicht|pas|t)\b)\w+[-\ ])?\w*(?:free|frei(?:e[mnrs]?)?)\b
      (?![-\ ](?:range|run|of|from)\b)
    | (?!non[-\ ](?:vegan|vegetarian|halal|kosher))
      (?:contains?\ )?(?:no|non|zero|without|ohne|keine?|sans)\b[-\ ]?\w*
    | (?:suitable\ )?(?:for\ )?(?:vegans?|vegetarians?|veggie|co?eliacs?)
    | (?:meat|dairy|milk|egg|gluten|wheat|flour|nut|soy|fish)less | df | gf
    | plant[-\ ]based | halal | kosher
    | vegane[mnrs]? | vegetarisch\w* | (?:rein\ )?pflanzlich\w* | fleischlos\w* | koscher\w*
    | v[eé]gane?s? | v[eé]g[eé]ta(?:l|le|ux|lien|lienne|rien|rienne)s? | ca(?:s|c)her
    )\b""", re.IGNORECASE | re.VERBOSE)
#: What a note is made of: between commas, but a claim is not cut in two.
_PART_RE = re.compile(rf"(?:{_CLAIM_RE.pattern}|[^,;\n])+", re.IGNORECASE | re.VERBOSE)
#: Ends right before a claim that is denied: "not vegan", "isn't always vegan".
_DENIED_RE = re.compile(r"""(?:\b(?:not|non|nicht|pas) | n['’]t)
    (?:[-\s]+(?:a|always|certified|guaranteed|necessarily|really|strictly))?[-\s]+$""",
                        re.IGNORECASE | re.VERBOSE)
#: What a claim leaves hanging when it is taken out of a text.
_HANGING = frozenset("but and or also aber und oder mais et ou , ; : & + / -".split())
#: Of `states`: from here on an allergen is there, or may be.
_THERE = 2


class Unclear(ValueError):
    """Two old rows could be meant. The message is written for the person."""


class Merged(NamedTuple):
    rows: list
    #: What was kept though nobody sent it, and what went; None when every row
    #: was complete, so that there was nothing to do.
    changes: dict | None


def _text(row: dict) -> str:
    return " ".join(str(row.get("display") or "")[:_LONGEST].split())


def _said(row: dict, field: str) -> str:
    return " ".join(str(row.get(field) or "").split())


def _words(text: str) -> list[str]:
    # ("200g/7oz" says "g/7oz", which the parser may have put in the variety.)
    return [food_resolve.singularize(word)
            for word in re.findall(r"\d+|[^\W\d_]+", text.casefold())]


def _says(text: str, phrase: str) -> bool:
    """Whether the words of `phrase` stand in `text`, in that order."""
    said, wanted = _words(text), _words(phrase)
    return any(said[at:at + len(wanted)] == wanted
               for at in range(len(said) - len(wanted) + 1))


def _food_of(text: str) -> str:
    """What food a line is about, for comparing two lines."""
    rest = units.parse_line(text)["rest"]
    head = re.split(r"[,;(\[]", re.sub(r"\([^()]*\)|\[[^\[\]]*\]", " ", rest))[0]
    words = _words(head)
    while words and words[0] in _BATCHES | {"of"}:
        words = words[1:]
    if _JOINS & set(words):
        return " ".join(words)
    return " ".join(_words(food_resolve.match_key(" ".join(words))))


class _Old:
    """An old row, and what it says that its line does not."""

    def __init__(self, at: int, row: dict):
        self.at, self.row, self.text = at, row, _text(row)
        self.food = _food_of(self.text)
        name = _said(row, "food")
        self.beside = {field: said for field in ("note", "qualifier")
                       if (said := _said(row, field)) and not _says(self.text, said)}
        if name and _food_of(name) != self.food and not _says(self.text, name):
            self.beside["food"] = name
        if row.get("refRecipeId"):
            self.beside["refRecipeId"] = str(row["refRecipeId"])

    def told(self, field: str) -> str:
        if field == "refRecipeId":
            name = _said(self.row, "refRecipeName")
            return f"link to the recipe '{name}'" if name else "link to a recipe"
        label = {"qualifier": "variety"}.get(field, field)
        return f"{label} '{self.beside[field]}'"

    def __str__(self):
        held = ", ".join(self.told(field) for field in self.beside)
        return f"'{self.text}'" + (f" ({held})" if held else "")


class _New:
    def __init__(self, at: int, row: dict):
        self.at, self.row, self.text = at, row, _text(row)
        self.food = _food_of(self.text)
        self.missing = {field for field in _BESIDE if field not in row}
        if "foodId" in row or row.get("refRecipeId"):
            self.missing.discard("food")
        #: Sent as an editor does, that says of every field what it is now. Not
        #: every one of them says that there is no link, when there is none.
        self.whole = "section" in row and self.missing <= {"refRecipeId"}


def _open(olds: list[_Old], news: list[_New], *, any_at_all=False) -> list[str]:
    """The fields that would come out differently with another one of `olds`, or
    with none of them, and that not all of `news` say themselves."""
    return [field for field in _BESIDE
            if any(field in new.missing for new in news)
            and (len({old.beside.get(field) for old in olds}) > 1
                 or any_at_all and field in olds[0].beside)]


def _refuse(olds: list[_Old], news: list[_New], fields: list[str], is_food, states):
    """Says what to send, in the names every client uses, so that the same edit
    with that in it is saved."""
    asked = [new for new in news if set(fields) & new.missing]
    lines = " and ".join(f"'{new.text}'" for new in asked)
    # (With several old lines, nobody knows whose words to put in.)
    only, gone, first = dict(olds[0].beside) if len(olds) == 1 else {}, [], asked[0]
    if only and _may_be_another(olds[0], first):
        if _names_another(olds[0], first, is_food):
            only = {field: text for field, text in only.items() if field == "note"}
        for field in [f for f in ("note", "qualifier") if f in only and f in fields]:
            only[field], claims = _without_claims(olds[0], first, field, states)
            gone += claims
    like = json.dumps({"display": asked[0].text,
                       **{field: only.get(field, "") for field in fields}},
                      ensure_ascii=False)
    held = "; ".join(f"'{old.text}' with " + (", ".join(
        f'{field} "{old.beside[field]}"' + (
            f" (the recipe '{name}')" if field == "refRecipeId"
            and (name := _said(old.row, "refRecipeName")) else "")
        for field in fields if field in old.beside) or "none of these") for old in olds)
    raise Unclear(
        f"Nothing was saved: it is not clear which of the old lines {lines} "
        f"stands for. Write each of these lines as an object, like {like}, with "
        f"what it should have; \"\" is nothing.{_left_out(gone)} The old lines are {held}.")


def _pair(olds: list[_Old], news: list[_New], is_food, states) -> dict[int, _Old]:
    """The old row that each new one stands for, by the place of the new one.
    By id, then by the same text, then by a similar text, then by place."""
    pairs: dict[int, _Old] = {}
    used: set[int] = set()

    def join(some_old, some_new):
        for old, new in zip(some_old, some_new):
            pairs[new.at] = old
            used.add(old.at)

    def left(by):
        """The rows without a partner, in groups with the same `by`."""
        groups = defaultdict(lambda: ([], []))
        for old in olds:
            if old.at not in used:
                groups[by(old)][0].append(old)
        for new in news:
            if new.at not in pairs:
                groups[by(new)][1].append(new)
        return [(o, n) for o, n in groups.values() if o and n]

    ids = {str(old.row["id"]): old for old in olds if old.row.get("id")}
    for new in news:
        old = ids.get(str(new.row.get("id") or ""))
        if old and old.at not in used:
            join([old], [new])

    def same_place(old, new):
        return len(olds) == len(news) and old.at == new.at

    by_food = left(lambda row: row.food)
    for some_old, some_new in left(lambda row: row.text.casefold()):
        if len(some_old) == 1:
            some_new = sorted(some_new, key=lambda n: n.at != some_old[0].at)
        elif len(some_old) != len(some_new) and (fields := _open(some_old, some_new)):
            _refuse(some_old, some_new, fields, is_food, states)
        join(some_old, some_new)

    # "1 cup rice, 2 cups rice" that comes back as "2 cups rice, 4 cups rice"
    # was doubled: the line that is still there is another one now.
    for some_old, some_new in by_food:
        found = [new.at in pairs for new in some_new]
        if (len(some_old) == len(some_new) and any(found) and not all(found)
                and (fields := _open(some_old, some_new))
                and any(pairs.get(new.at, old) is not old
                        for old, new in zip(some_old, some_new))):
            _refuse(some_old, some_new, fields, is_food, states)

    for some_old, some_new in left(lambda row: row.food):
        if not some_old[0].food:
            continue
        if len(some_old) == 1 < len(some_new) and some_old[0].beside:
            there = [new for new in some_new if new.at == some_old[0].at]
            if not there and (fields := _open(some_old, some_new, any_at_all=True)):
                _refuse(some_old, some_new, fields, is_food, states)
            some_new = there or some_new
        elif len(some_old) > 1 and not (
                len(some_old) == len(some_new)
                and all(map(same_place, some_old, some_new))) and (
                fields := _open(some_old, some_new)):
            _refuse(some_old, some_new, fields, is_food, states)
        join(some_old, some_new)

    # What stands between the same two neighbours.
    gap_of = {}
    for rows, place in ((olds, lambda row: row.at if row.at in used else None),
                        (news, lambda row: pairs[row.at].at if row.at in pairs else None)):
        before, waiting = -1, []
        for row in [*rows, None]:
            at = place(row) if row else -2
            if at is None:
                waiting.append(row)
                continue
            for one in waiting:
                gap_of[one] = (before, at)
            before, waiting = at, []
    for some_old, some_new in left(gap_of.get):
        if len(some_old) == len(some_new) == 1:
            join(some_old, some_new)
        elif all(_names_another(old, new, is_food) for old in some_old for new in some_new):
            continue                                # these went, those are new
        elif fields := _open([*some_old, _Old(-1, {})], some_new):
            _refuse(some_old, some_new, fields, is_food, states)
    return pairs


def _may_be_another(old: _Old, new: _New) -> bool:
    """Known or not: "2 EL Erdnussbutter" may be the same food or any other."""
    return bool(new.text) and new.food not in (old.food, _food_of(_said(old.row, "food")))


def _names_another(old: _Old, new: _New, is_food: Callable[[str], bool]) -> bool:
    """Whether the new text clearly says another food than the old one did."""
    if not new.food or new.food in (old.food, _food_of(_said(old.row, "food"))):
        return False
    return food_resolve.is_known(new.food) or is_food(new.food)


def _denied(text: str, claim: re.Match) -> bool:
    before = text[max(0, claim.start() - 40):claim.start()]     # (it is right before it)
    return bool(_DENIED_RE.search(before))


def _claims(text: str) -> list[str]:
    return [claim[0] for claim in _CLAIM_RE.finditer(text) if not _denied(text, claim)]


def _parts(text: str) -> list[str]:
    text = re.sub(r"[ \t]+", " ", text)
    return [part.strip() for part in _PART_RE.findall(text) if part.strip()]


def unclaimed(part: str) -> str:
    """`part` without its claims, and without what they leave hanging."""
    rest = _CLAIM_RE.sub(lambda claim: claim[0] if _denied(part, claim) else " ", part)
    rest = re.sub(r"\( ?\)|\[ ?\]", " ", " ".join(rest.split()))
    words = re.findall(r"\w+|\W", rest)
    first, last = 0, len(words)
    while first < last and (words[first].casefold() in _HANGING or words[first] in " ."):
        first += 1
    while first < last and (words[last - 1].casefold() in _HANGING or words[last - 1] == " "):
        last -= 1
    return " ".join("".join(words[first:last]).split())


def _still_true(old: _Old, new: _New, field: str, states) -> tuple[list, list, str]:
    """What of a note or variety may stand beside a line about another food, and
    what may not: a claim, and whatever would let the panel say less than it
    says of the line alone. Of a part that warns too, in the same breath, the
    warning stays; such a part is the third thing returned."""
    alone, stay, gone, mixed = states(new.text, ""), [], [], ""
    for part in _parts(old.row[field]):
        now = states(new.text, ", ".join([*stay, part]))
        claims = _claims(part)
        if not claims and not any(now.get(key, state) < state for key, state in alone.items()):
            stay.append(part)
            continue
        rest = unclaimed(part)
        if any(state >= _THERE and state > alone.get(key, 0)
               for key, state in states(new.text, rest).items()):
            stay.append(rest)
            gone += claims
            mixed = part
        else:
            gone.append(part)
    return stay, gone, mixed


def _without_claims(old: _Old, new: _New, field: str, states) -> tuple[str, list]:
    """What a refusal shows for `field`, and what it leaves out: copied as it
    stands, it says no less than the line alone. The old words, when nothing
    better can be made."""
    stay, gone, _ = _still_true(old, new, field, states)
    text, alone = ", ".join(stay), states(new.text, "")
    now = states(new.text, text)
    if any(now.get(key, state) < state for key, state in alone.items()):
        return old.row[field], []
    return text, gone


def _left_out(gone: list) -> str:
    return (f" (\"{', '.join(gone)}\" is left out there, because it was said of the "
            "old food. Put it back if it is true of the new one.)") if gone else ""


def _of_another_food(old: _Old, new: _New, field: str, states) -> tuple[str, str]:
    """`_still_true` as text, but a part that claims and warns is refused."""
    stay, gone, mixed = _still_true(old, new, field, states)
    if mixed:
        text, left_out = _without_claims(old, new, field, states)
        like = json.dumps({"display": new.text, field: text}, ensure_ascii=False)
        raise Unclear(
            f"Nothing was saved: '{new.text}' is another food than '{old.text}', "
            f"and myMeal cannot tell what of its {field} \"{mixed}\" is still "
            f"true. Write this line as an object, like {like}, with the {field} "
            "it should have; \"\" is nothing."
            + _left_out(left_out))
    return ", ".join(stay), ", ".join(gone)


def _said_of(line: str) -> str:
    """A line without the claims that it denies: those it does not say."""
    return _CLAIM_RE.sub(lambda claim: " " if _denied(line, claim) else claim[0], line)


def without_invented(line: str, text: str, states) -> tuple[str, list[str]]:
    """`text`, which a model gave as a note or variety of `line`, without what
    the line does not say of who may eat it; and what that was."""
    alone, stay, gone = states(line, ""), [], []
    said = _said_of(line)
    for part in _parts(text[:_LONGEST]):
        now = states(line, part)
        weaker = any(now.get(key, state) < state for key, state in alone.items())
        (stay if _says(said, part) or not (weaker or _claims(part)) else gone).append(part)
    return ", ".join(stay), gone


def added_claims(line: str, text: str) -> list[str]:
    """What `text`, a model's copy of `line`, says that the line does not."""
    said = _said_of(line)
    return [claim for claim in _claims(text) if not _says(said, claim)]


def carried(was: dict, text: str, is_food: Callable[[str], bool],
            states: Callable[[str, str], dict[str, int]]) -> tuple[dict, list[str]]:
    """What of the note, variety and food in `was` stays when somebody writes
    `text` over its line on the page, or another food into its box, by the rules
    of `merge`, and what went. Nothing is refused: the person is looking at it."""
    was = {**was, **{field: str(was.get(field) or "").strip()[:_LONGEST]
                     for field in ("note", "qualifier", "food")}}
    stays = {field: _said(was, field) for field in ("note", "qualifier", "food")}
    old, new = _Old(0, was), _New(0, {"display": text})
    gone = []
    if new.food in (old.food, _food_of(stays["food"])):
        return stays, gone
    if _names_another(old, new, is_food):
        # (A harmless word that stands in the line is the person's to edit.)
        for field in ("food", "qualifier"):
            if stays[field] and (field == "food" or field in old.beside):
                gone.append(stays[field])
                stays[field] = ""
    for field in ("note", "qualifier"):
        left, went = _without_claims(old, new, field, states)
        if went:
            stays[field] = left
            gone += went
    return stays, gone


def _filled(old: _Old, new: _New, is_food, states, kept: list, removed: list) -> dict:
    """`new`, with what it does not mention taken from `old`."""
    row, was = dict(new.row), old.row
    if not new.text:
        row["display"] = was.get("display") or ""
    text = new.text or old.text
    same = text.casefold() == old.text.casefold()
    row.setdefault("section", was.get("section") or "")
    # A line that is declared prose is that line; another one may not be.
    row.setdefault("freeText", bool(same and was.get("freeText")))

    food_sent = "food" in row or "foodId" in row
    if row.get("foodId"):
        another = row["foodId"] != was.get("foodId")
    elif _said(row, "food"):
        another = _food_of(_said(row, "food")) != _food_of(_said(was, "food"))
    else:
        another = _names_another(old, new, is_food)

    def keep(field, belongs_to_food):
        if field in row or (field == "food" and food_sent) or not was.get(field):
            return
        aside = field in old.beside
        if another and belongs_to_food:
            if aside:
                removed.append(f"{old.told(field)} of '{old.text}', because "
                               "the line names another food now")
            return
        # What the old line said itself, the new line says or does not.
        if not aside and not (
                _food_of(text) == old.food if field == "food" else _says(text, was[field])):
            if field == "food":
                removed.append(f"food '{was[field]}' of '{old.text}', because "
                               f"myMeal does not know what food '{text}' is")
            return
        stays, label = was[field], {"qualifier": "variety"}.get(field, field)
        if aside and _may_be_another(old, new) and field in ("note", "qualifier"):
            stays, gone = _of_another_food(old, new, field, states)
            if gone:
                removed.append(f"{label} '{gone}' of '{old.text}', because "
                               f"'{text}' may be another food")
            if not stays:
                return
        row[field] = stays
        if aside:
            kept.append(f"{old.told(field)} on '{text}'" if stays == was[field]
                        else f"{label} '{stays}' on '{text}'")

    keep("note", False)
    keep("qualifier", True)
    keep("food", True)
    keep("refRecipeId", True)

    if not {"quantity", "unit", "unitId"} & set(row):
        amount = units.parse_line(text)
        if same or (row.get("refRecipeId") and not amount["qty"]):
            row["quantity"], row["unit"] = was.get("quantity") or 0, was.get("unit") or ""
        elif row.get("refRecipeId"):
            # (Nothing else reads the amount of a linked recipe from its line.)
            first = (_words(amount["rest"]) or [""])[0]
            row["quantity"] = amount["qty"]
            row["unit"] = amount["unit"] or (first if first in _BATCHES else "")
    return row


def _emptied(old: _Old, new: _New) -> list[str]:
    """What only stood beside the old line, and was sent empty with the new one."""
    row, gone = new.row, []
    for field, held in old.beside.items():
        names = ("food", "foodId") if field == "food" else (field,)
        if (any(name in row for name in names) and not any(row.get(name) for name in names)
                and not _says(new.text, held)):
            gone.append(f"{old.told(field)} of '{old.text}', because it was sent empty")
    return gone


def merge(old: list, new, is_food: Callable[[str], bool],
          states: Callable[[str, str], dict[str, int]]) -> Merged:
    """`new` as it can be stored. `old` are the rows it replaces, in the shape
    of a version snapshot, with an `id` and a `refRecipeName` if there is one.
    `states` gives what the allergen panel says of a line and a note, by key, as
    a number: the higher, the more it warns, from `_THERE` on for a reason."""
    if not isinstance(new, list) or not all(isinstance(row, dict) for row in new):
        return Merged(new, None)
    olds = [_Old(at, row) for at, row in enumerate(
        row for row in old or [] if isinstance(row, dict))]
    ids = {str(row.row["id"]) for row in olds if row.row.get("id")}
    news = [_New(at, row) for at, row in enumerate(new[:_MOST])]
    # (A row with neither line nor id has nothing to be recognised by.)
    known = [n for n in news if n.text or str(n.row.get("id") or "") in ids]
    linked = any(row.row.get("refRecipeId") for row in olds)
    if not olds or all(n.whole and not (linked and n.missing) for n in known):
        return Merged(new, None)
    for row in known:
        if not row.whole and (odd := sorted(map(str, set(row.row) - _KNOWN))):
            raise Unclear(
                f"Nothing was saved: a line has no field '{odd[0]}'. Beside "
                "\"display\" it can have \"note\", \"qualifier\" (the variety), "
                "\"food\", \"refRecipeId\" (a linked recipe) and \"section\".")
    pairs = _pair(olds, known, is_food, states)
    sections = defaultdict(set)
    for row in olds:
        sections[row.food].add(_said(row.row, "section"))
    rows, kept, removed = list(new), [], []
    for row in known:
        old_row = pairs.get(row.at)
        if old_row:
            removed += _emptied(old_row, row)
        if old_row and not (row.whole and not old_row.row.get("refRecipeId")):
            rows[row.at] = _filled(old_row, row, is_food, states, kept, removed)
        elif not old_row and "section" not in row.row and row.food and len(
                sections.get(row.food, ())) == 1:
            # A line that was split in two, or doubled, is still for its part.
            rows[row.at] = {**row.row, "section": next(iter(sections[row.food]))}
    stay = {old.at for old in pairs.values()}
    removed += [f"the line {old}" for old in olds if old.at not in stay]
    return Merged(rows, {"kept": kept, "removed": removed})
