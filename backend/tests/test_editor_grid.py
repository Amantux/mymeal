"""Editing one field of a recipe line never touches the words of another.

A grid, because three rounds of examples each missed a case: every line the
pantry tests know, by every way a line gets into the editor, by every edit of
one field, through the editor's own helpers and the real API, saved twice. The
rows are read back as the recipe page reads them, with GET, which adds weights
to a line. (Every line that a review found, and one in SAMPLE of the others: all
of them passed when this was written, and took CI three minutes more.) In every cell:

* a word that is gone from the line was in the box that was edited, and a word
  that is new was typed into it;
* the second save changes nothing;
* "you can make this" is not said where it was not said before, unless the
  amount was what was edited.
"""
import json
import re
from collections import Counter
from itertools import product
from types import SimpleNamespace

import pytest
from fixtures import pantry_lines, pantry_recipes, pantry_recipes_24
from test_editor_round_trip import (  # noqa: F401 - the mark is this file's too
    LOADED,
    TYPED,
    VOLUMES,
    _run,
    editor,
    parse,
    pytestmark,
)
from test_pantry_lines import _LINES, _stock

from app.extensions import db
from app.models import RecipeIngredient
from app.services import ingredient_rows, inventory, pantry_names, units

_API = "/api/v1/recipes"

#: Lines the reviews of this editor lost words of, and the names the catalog
#: has for their foods.
REVIEWED = [
    ("2 dozen eggs, beaten", "egg"), ("2 dozen shrimp", "prawn"),
    ("2 dozen scallions", "green onion"), ("2 dozen eggplants", "aubergine"),
    ("2-3 pounds potatoes", "potato"), ("three eggs, beaten", "egg"),
    ("2 dozen large eggs, beaten", "egg"),
    ("200 g butter, plus 50 g for greasing", "butter"),
    ("200 g butter, plus extra for greasing", "butter"),
    ("1 1/2 cups (190 g) plain flour, sifted", "flour"),
    ("1 lemon, plus 1 lemon to serve", "lemon"),
    ("2 bunches spring onions, trimmed", "green onion"),
    ("1 tbsp. (15ml) olive oil", "olive oil"),
    ("A good knob of butter", "butter"), ("Salt", "salt"),
    ("- 2 eggs", "egg"), ("½ tsp salt (or more)", "salt"),
    ("1 chopped onion", "onion"), ("Juice of 2 limes", "lime"),
]


SAMPLE = 8


def _cases():
    """``(line, catalog name of its food, stock)``, each line once."""
    cases = [(line, name, [(name.capitalize(), 1, "count")])
             for line, name in REVIEWED]
    cases += [(f"{q} {u} {f}".replace("  ", " ").strip(), f,
               [(f.capitalize(), 1, "g")]) for (q, u, f), _ in TYPED]
    cases += [(row["display"], row["food"], [(row["food"], 1, "g")])
              for row in LOADED]
    cases += [(line, "flour", [("Flour", 1, "g")]) for line in VOLUMES]
    known = len(cases)
    # (No catalog links "milk (3.5% fat)" to the fat-free milk on the shelf.)
    cases += [(line, None if re.search("(?i)fat[- ]free", stock[0][0])
               else stock[0][0].lower(), stock)
              for line, stock, _ in _LINES]
    cases += [(line, None, [(line.split(",")[0].capitalize(), 1, "g")])
              for line, _, _ in pantry_lines.NO_AMOUNT]
    for recipes, kitchen in (
            (pantry_recipes.RECIPES, pantry_recipes.PANTRY),
            (pantry_recipes_24.RECIPES, pantry_recipes_24.KITCHEN)):
        for line, lots, cut in (row for rows in recipes.values() for row in rows):
            lots = (lots,) if isinstance(lots, str) else lots or ()
            cases.append((line, lots[0].lower() if len(lots) == 1 else None,
                          [(lot, cut, kitchen[lot][1]) for lot in lots]))
    cases = cases[:known] + cases[known::SAMPLE]
    return list({case[0]: case for case in cases}.values())


CASES = _cases()
#: How a line came to be stored: only as text, read by the parser, or linked to
#: the food of the catalog, which may spell it another way.
#: Or by a client whose fields and text say different things.
STORED = ["text", "parsed", "linked", "apart"]
#: How its row then gets into the editor.
OPENED = ["recipe", "with weights", "as written", "experiment", "restored", "import review", "paste", "tidied"]
EDITS = {
    "nothing": {}, "amount": {"quantity": "7"}, "unit": {"unit": "kg"},
    "food": {"food": "tofu"}, "note": {"note": "chopped"},
    "section": {"section": "For the top"}, "order": {}, "line": {"line": " (local)"},
}
_BOX = {"amount": "quantity"}
#: Where a line is read anew on the way in, and may be linked to its food for
#: the first time. That is no edit: what can be made is compared from there.
REREAD = {"import review", "paste", "tidied"}


class _Kitchen:
    """The API, asked once for each row it is sent: what it makes of a row does
    not depend on the rows around it, and there are thousands."""

    def __init__(self, client):
        self.client = client
        self.saved = {"recipe": {}, "experiment": {}}
        self.recipe_of = {}

    def _new(self, rows):
        made = self.client.post(_API, json={"name": "Part", "ingredients": rows})
        assert made.status_code == 201, made.get_json()
        return made.get_json()

    def _read(self, rid, view=""):
        """The rows of a recipe, as its page gets them."""
        rows = self.client.get(f"{_API}/{rid}{view}").get_json()["ingredients"]
        self.recipe_of.update((row["id"], rid) for row in rows)
        return rows

    def shown(self, saved, view):
        """The same rows, in another view of their recipes."""
        rids = dict.fromkeys(self.recipe_of[row["id"]] for row in saved)
        rows = {row["id"]: row for rid in rids for row in self._read(rid, view)}
        return [rows[row["id"]] for row in saved]

    def _experiment(self, rows):
        """Saved into an experiment, and that promoted."""
        url = f"{_API}/{self._new([])['id']}/versions"
        url += "/" + self.client.post(url, json={"label": "x"}).get_json()["id"]
        assert self.client.put(url, json={
            "name": "Part", "ingredients": rows}).status_code == 200
        return self.client.post(f"{url}/promote").get_json()

    def save(self, rows, way="recipe"):
        """Each of `rows` as it is read back."""
        known = self.saved[way]
        keys = [json.dumps({**row, "position": 0}, sort_keys=True) for row in rows]
        new = list({key: row for key, row in zip(keys, rows)
                    if key not in known}.items())
        for at in range(0, len(new), 200):
            part = [{**row, "position": n} for n, (_, row) in enumerate(new[at:at + 200])]
            back = self._read((self._new if way == "recipe" else self._experiment)(part)["id"])
            assert len(back) == len(part)
            known.update(zip((key for key, _ in new[at:at + 200]), back))
        return [known[key] for key in keys]

    def snapshot(self, rows):
        """`rows` as an experiment of their recipe holds them."""
        out = []
        for at in range(0, len(rows), 200):
            rid = self._new(rows[at:at + 200])["id"]
            out += self.client.post(f"{_API}/{rid}/versions", json={
                "label": "x"}).get_json()["snapshot"]["ingredients"]
        return out


def _store(kitchen, how):
    """The cases, and the rows that a client sends for them."""
    if how == "apart":
        rows = [(row, stock) for row, stock, _ in pantry_lines.ROWS
                if row["display"]]
        return [(row["display"], row.get("food", stock[0][0].lower()), stock)
                for row, stock in rows], [
            {"food": stock[0][0].lower(), **row,
             "freeText": row.get("free_text", False)} for row, stock in rows]
    read = parse(kitchen.client, [line for line, _, _ in CASES])
    if how == "text":
        return CASES, [{"display": line} for line, _, _ in CASES]
    if how == "parsed":
        return CASES, read
    return CASES, [{"display": line, "quantity": r["quantity"], "unit": r["unit"],
             "food": name or r["food"], "note": r["note"]}
            for r, (line, name, _) in zip(read, CASES)]


def _open(kitchen, how, cases, sent, stored):
    """``(source, rows, more)`` for ``editor``: what the screen is handed."""
    if how == "recipe":
        return "loaded", stored, {}
    if how in ("with weights", "as written"):
        return "loaded", kitchen.shown(stored, "?units=" + (
            "weight" if how == "with weights" else "as_written")), {}
    if how == "experiment":
        return "loaded", kitchen.snapshot(sent), {}
    if how == "restored":
        return "loaded", kitchen.save(kitchen.snapshot(sent), "experiment"), {}
    read = parse(kitchen.client, [row["stored"]["display"] for row in stored])
    if how == "paste":
        return "parsed", read, {}
    # What a model makes of each line: its food under the catalog's name. An
    # import keeps the row for the lines it has nothing for; so does Tidy.
    model = [{**r, "food": name or ""} for r, (_, name, _) in zip(read, cases)]
    return ("reviewed" if how == "import review" else "tidied", stored,
            {"proposals": model})


def _kept(row):
    return (row["stored"]["display"], row["stored"]["quantity"] or 0, (row["unit"] or {}).get("name"),
            (row["food"] or {}).get("name"), row["note"], row["qualifier"],
            row["section"], row["freeText"])


def _words(text):
    return Counter(re.findall(r"\d+(?:[.,/]\d+)*|[^\W\d_]+|[^\w\s,;()]",
                              (text or "").lower()))


def _same(word, box):
    """Whether a word of the line is one the box shows, as the catalog spells
    it."""
    def stems(w):
        return {w, w.removesuffix("s"), w.removesuffix("es"),
                re.sub("ies$", "y", w)}
    return any(stems(word) & stems(b) or units.canonical_unit(word) == b
               for b in box)


_judged = {}


def _can_make(app, saved, shelves):
    """Whether each saved row, on its own, is one there is enough for: with
    too little of its food on the shelf, and with a great deal."""
    out = []
    with app.app_context():
        for row, (names, stocks) in zip(saved, shelves):
            key = (names, _kept(row))
            if key not in _judged:
                recipe = SimpleNamespace(
                    id="r", name="R", slug="r",
                    ingredients=[db.session.get(RecipeIngredient, row["id"])])
                _judged[key] = [
                    inventory.rank_recipes([recipe], stock)[0]["canMake"]
                    for stock in stocks]
            out.append(_judged[key])
    return out


def _again(kitchen, saved):
    sent = editor(kitchen.client, "loaded", saved)["payload"]
    assert len(sent) == len(saved)
    return kitchen.save(sent)


#: Not the 2 of "2% milk", or the 70 of "70% dark chocolate": they say which.
_AMOUNT_RE = re.compile(
    r"\d(?![\d.,]*\s?%\s*(?:milk|fat|lean|(?:dark )?chocolate)\b)|\b(?:an?|one|two|three|four|six|twelve|dozen|half|few|couple)\b")


def _wrong(edit, line, now, row):
    """What an edit did to a line that it should not have."""
    in_box = not (row["asWritten"] or row["freeText"])
    if edit in ("nothing", "section", "order") or in_box is (edit == "line"):
        if now != line:
            yield "changed"
        return
    if edit == "food" and _AMOUNT_RE.search(row["food"]):
        yield "an amount in the food box"
    box = str(row[_BOX.get(edit, edit)] or "") if in_box else ""
    # Two ways a box shows the line's words as others: a number for "1½", and
    # the catalog's name for a food the line calls something else.
    lost = [w for w in _words(line) - _words(now)
            if not _same(w, _words(box)) and w not in "-&."]
    if edit == "amount" and all(w[0].isnumeric() for w in lost):
        lost = []
    if edit == "food" and len(lost) == 1 and lost[0].isalpha():
        lost = []
    if lost:
        yield f"lost {lost}"
    if _words(now) - _words(line) - _words(" ".join(EDITS[edit].values())):
        yield "new words"


def _may_gain(edit, row, gained, line):
    """The cells where "you can make this" may come of an edit that was not of
    the amount box, because the amount is what it changed all the same."""
    if edit == "amount":
        return True
    if edit == "unit":      # half of the amount; never with too little there
        return not gained[0] or line == "200 g water"
    if edit == "food":      # another food's rules; the box held no amount
        return True
    if edit == "note":      # "or 900 g", "dried": typed over, by hand
        # (Thyme or tuna that is chopped is fresh, which may be on the shelf.)
        return bool(row["note"]) or (EDITS["note"]["note"] == "chopped"
                                     and pantry_names.may_be_dried(row["food"]))
    return False


def _claimed(row):
    """Whether its variety or note says who may eat it, like "vegan". That goes
    with the old food, and the page names it: see test_edit_by_line.py."""
    return any(ingredient_rows.unclaimed(row[field] or "") != (row[field] or "").strip()
               for field in ("qualifier", "note"))


def _shelves(cases, renamed=None):
    return [(str((renamed, stock)), [_stock([(renamed or name, amount, unit) for name, amount, unit in stock]),
             _stock([(renamed or name, (amount or 1) * 1000, unit)
                     for name, amount, unit in stock])]) for _, _, stock in cases]


@pytest.mark.parametrize("how_stored", STORED)
def test_an_edit_of_one_field(auth_client, app, how_stored):
    kitchen = _Kitchen(auth_client)
    cases, sent = _store(kitchen, how_stored)
    stored = kitchen.save(sent)
    wrong = []
    for how_opened, (edit, values) in product(OPENED, EDITS.items()):
        def report(what, *more):
            wrong.append((edit, what, how_opened, *more))
        if edit == "nothing":
            could = _can_make(app, stored, _shelves(cases))
            source, rows, more = _open(kitchen, how_opened, cases, sent, stored)
        got = editor(auth_client, source, rows, edit=values, **more)
        shown, payload = got["rows"], got["payload"]
        assert len(payload) == len(cases)
        if edit == "order":
            payload = [{**row, "position": n}
                       for n, row in enumerate(payload[::-1])]
        first = kitchen.save(
            payload, "experiment" if how_opened == "experiment" else "recipe")
        if how_opened == "import review":
            # That screen saves a line it has nothing for as the import left
            # it, with no food. The editor is what reads it, the first time.
            first = _again(kitchen, first)
        again = _again(kitchen, first)
        if edit == "order":
            first, again = first[::-1], again[::-1]
        can = _can_make(app, again, _shelves(cases, "Tofu" if edit == "food" else None))
        if edit == "nothing" and how_opened in REREAD:
            could = can
        for n, (line, _, _) in enumerate(cases):
            row, now = shown[n], first[n]["stored"]["display"]
            if edit == "food" and _claimed(row):
                continue
            for what in _wrong(edit, line, now, row):
                report(what, line, now, row["food"])
            kept = " ".join(map(str, _kept(first[n]))).lower()
            beside = [w for w in _words(f"{row['note']} {row['qualifier']}")
                      if w not in kept and w != "or"]  # the parser's own word
            if beside and edit != "note":
                report("lost beside the line", line, now, beside)
            if _kept(first[n]) != _kept(again[n]):
                report("second save", _kept(first[n]), _kept(again[n]))
            gained = [c and not b for c, b in zip(can[n], could[n])]
            if any(gained) and not _may_gain(edit, row, gained, line):
                report("can make", line, now, row["food"], row["note"], gained)
    assert not wrong, f"{len(wrong)}:\n" + "\n".join(map(str, wrong))
