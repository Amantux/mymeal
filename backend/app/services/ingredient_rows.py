"""Ingredient rows that a client sends back with less than they held.

An ingredient list is replaced as a whole. A client that knows only the lines
(an assistant, Home Assistant) sends `{"display": ...}`, and what stood beside
the line went with every save: the note "with peanuts" on "1 cup rice", and
with it "contains peanuts" (#137). So a row is given back what its request does
not mention, from the old row it stands for.

Three rules hold it together. A field that IS sent counts, an empty one too:
that is how something is removed. A row that sends every field, as the editor
does, is not touched. And nothing is guessed: when two old rows could be meant
and it matters which, `Unclear` is raised and the caller saves nothing.
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Callable, NamedTuple

from . import food_resolve, units

#: A row with all of these, and a food in one form or another, is complete.
_FIELDS = ("note", "qualifier", "section")
_FOODS = ("food", "foodId", "refRecipeId")
#: What `recipes._set_ingredients` stores of a line.
_LONGEST = 1000
#: ...and how many of them. (Not worth reading more than can be kept.)
_MOST = 200
#: Count makings of a linked recipe, and are no part of its name.
_BATCHES = frozenset({"batch", "unit", "portion", "serving", "recipe"})
_JOINS = frozenset({"and", "or", "with", "without"})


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
    return [food_resolve.singularize(word)
            for word in re.findall(r"[^\W_]+", text.casefold())]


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
        self.complete = (all(field in row for field in _FIELDS)
                         and any(field in row for field in _FOODS))


def _alike(olds: list[_Old]) -> bool:
    """Whether it makes no difference which of them is taken."""
    return all(old.beside == olds[0].beside for old in olds)


def _refuse(olds: list[_Old], news: list[_New]):
    if all(new.complete for new in news):
        return
    lines = " and ".join(f"'{new.text}'" for new in news if not new.complete)
    raise Unclear(
        f"Nothing was saved: it is not clear which of the old lines {lines} "
        f"stands for: {'; '.join(map(str, olds))}. Send the note, variety, food "
        "and link of these lines too, or their id, or change one line at a time.")


def _pair(olds: list[_Old], news: list[_New]) -> dict[int, _Old]:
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
        elif len(some_old) != len(some_new) and not _alike(some_old):
            _refuse(some_old, some_new)
        join(some_old, some_new)

    # "1 cup rice, 2 cups rice" that comes back as "2 cups rice, 4 cups rice"
    # was doubled: the line that is still there is another one now.
    for some_old, some_new in by_food:
        found = [new.at in pairs for new in some_new]
        if (len(some_old) == len(some_new) and any(found) and not all(found)
                and not _alike(some_old)
                and any(pairs.get(new.at, old) is not old
                        for old, new in zip(some_old, some_new))):
            _refuse(some_old, some_new)

    for some_old, some_new in left(lambda row: row.food):
        if not some_old[0].food:
            continue
        if len(some_old) == 1 < len(some_new) and some_old[0].beside:
            there = [new for new in some_new if new.at == some_old[0].at]
            if not there:
                _refuse(some_old, some_new)
            some_new = there or some_new
        elif len(some_old) > 1 and not _alike(some_old) and not (
                len(some_old) == len(some_new)
                and all(map(same_place, some_old, some_new))):
            _refuse(some_old, some_new)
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
        elif any(old.beside for old in some_old):
            _refuse(some_old, some_new)
    return pairs


def _names_another(old: _Old, new: _New, is_food: Callable[[str], bool]) -> bool:
    """Whether the new text clearly says another food than the old one did."""
    if not new.food or new.food in (old.food, _food_of(_said(old.row, "food"))):
        return False
    return food_resolve.is_known(new.food) or is_food(new.food)


def names_another_food(was: dict, text: str, is_food: Callable[[str], bool]) -> bool:
    """Whether `text`, written over the line of the row `was`, says another food."""
    return _names_another(_Old(0, was), _New(0, {"display": text}), is_food)


def _filled(old: _Old, new: _New, is_food, kept: list, removed: list) -> dict:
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
            return
        row[field] = was[field]
        if aside:
            kept.append(f"{old.told(field)} on '{text}'")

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


def merge(old: list, new, is_food: Callable[[str], bool]) -> Merged:
    """`new` as it can be stored. `old` are the rows it replaces, in the shape
    of a version snapshot, with an `id` and a `refRecipeName` if there is one."""
    if not isinstance(new, list) or not all(isinstance(row, dict) for row in new):
        return Merged(new, None)
    olds = [_Old(at, row) for at, row in enumerate(
        row for row in old or [] if isinstance(row, dict))]
    ids = {str(row.row["id"]) for row in olds if row.row.get("id")}
    news = [_New(at, row) for at, row in enumerate(new[:_MOST])]
    # (A row with neither line nor id has nothing to be recognised by.)
    known = [n for n in news if n.text or str(n.row.get("id") or "") in ids]
    if not olds or all(n.complete for n in known):
        return Merged(new, None)
    pairs = _pair(olds, known)
    rows, kept, removed = list(new), [], []
    for row in known:
        if row.at in pairs and not row.complete:
            rows[row.at] = _filled(pairs[row.at], row, is_food, kept, removed)
    stay = {old.at for old in pairs.values()}
    removed += [f"the line {old}" for old in olds if old.at not in stay]
    return Merged(rows, {"kept": kept, "removed": removed})
