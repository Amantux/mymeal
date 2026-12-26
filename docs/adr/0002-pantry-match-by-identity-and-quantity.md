# ADR-0002: "What can I cook" matches by food identity and compares real amounts

**Status:** accepted · **Implemented:** `services/inventory.py`,
`services/edibl.py::get_stock`, three functions in `services/food_reference.py`.
Edibl's half is its `docs/integration.md` §1a.

## Context

myMeal ranks recipes against the stock a companion Edibl holds. Until now it did
so by **name** and by **presence**: an ingredient was "covered" when some lot's
name canonicalised to the same food, and a recipe's score was the share of
ingredients covered. Two things followed:

- A lot called "Tesco Finest Clear Blossom" was not honey, although Edibl had
  recorded — as a deliberate, per-product human decision (its ADR-0006) — that
  it is exactly foodcore's `usda:169640`. Edibl served that on the product and
  not on the stock row, and myMeal dropped everything but four fields anyway.
- 10 g of flour covered a recipe needing 500 g. Quantity was never compared.

Both apps pin the same foodcore and ship the same dataset. This is the one place
the shared food identity should decide something, and it was not consulted.

## The contract (Edibl `GET /api/v1/stock` → `items[]`)

Additive only. A field is never renamed or removed.

| Field | Type | Meaning | What myMeal reads it for |
|---|---|---|---|
| `product.name` | string | Product name. | The name match — the fallback when either side has no food identity. |
| `product.foodIdentity` | `{foodKey: string, datasetVersion: string}` \| `null` | The FoodCore identity persisted on the product (Edibl ADR-0006), exactly as stored. `null` = none. `datasetVersion` is the snapshot the key was chosen in; a key only means something against that snapshot. | The identity match: the pair, compared with myMeal's own snapshot. On a lot matched by name instead, which state the key's food declares (cooked, dried, canned…). |
| `product.brand` | string \| `null` | The product's brand, as its household recorded it. `/stock` has sent it all along. | Taken off the lot's name before the name match, where it stands there as whole words. |
| `quantity` | number \| `null` | Raw amount in `unit`. `null` for a presence / unknown lot. | Compared only with a recipe line in the very same unit. `0` is "none left". |
| `unit` | string | Raw unit, as stored. | As above; never converted by myMeal. |
| `baseQuantity` | `{value: number, unit: "g" \| "ml" \| "count"}` \| `null` | `quantity` + `unit` normalised to the dimension's base unit, so lots in different units add up and the consumer never learns Edibl's unit spellings. `null` — never 0 — when there is no honest number: a presence / unknown lot, a unit with no base (pack, can, serving, a level, anything unregistered), or an amount that is not finite and non-negative once converted. Never food-aware: a litre stays 1000 ml. | Every other comparison, and adding lots up. `value: 0` is "none left". |
| `quantityKind` | string | `exact` / `estimated` / `approximate` / `presence` / `unknown`. | One value only: `unknown` — not known to be there, so it cannot satisfy a recipe line that asks for no amount. Every other value, and the field's absence, are treated alike (an estimated amount is a number). |
| `expiryDate` | ISO datetime \| `null` | Effective expiry. | A lot dated before today stays on hand and is left out of every sum. |

`product.foodIdentity` and `baseQuantity` are the two new fields. myMeal reads
no other field of the row, and takes each of these only in the shape above: a
value of another type is dropped (the row is still used), a row that is not an
object with a string name is skipped.

## What myMeal says per ingredient (`POST /api/v1/ai/suggest` → `suggestions[].ingredients[]`)

| Field | Type | Meaning |
|---|---|---|
| `ingredient` | string | The recipe line as written. |
| `onHand` | boolean | Some lot of this food is in stock, in any amount. |
| `matchedOn` | `"identity"` \| `"name"` \| `null` | How the lot was matched; `null` when not on hand. `identity` only if every lot counted was matched by key. |
| `quantity` | `"enough"` \| `"short"` \| `"unknown"` | Three states. `unknown` is never `enough`, and one `unknown` withholds `canMake`. |
| `basis` | `"compared"` \| `"no_amount_required"` \| `"assumed"` \| `null` | Why `quantity` is what it is. `compared`: amounts were compared (`enough` or `short`). `no_amount_required`: the line asks for no amount, or for no more than a pinch — every word of it names the food (or both foods of "salt and pepper"), or a grade of it, or says how it is prepared or what it is for ("salt, to taste", "a pinch of salt"; not "two dozen eggs", not "a pound of butter") — and the food is on hand — `enough` with nothing compared; it does not count toward `unknownCount` and does not block `canMake`. `assumed`: tap water, `enough` in any amount without being on hand. `null`: nothing was compared (`unknown`, or not on hand). |
| `shortBy` | `{quantity: number, unit: string}` \| `null` | How much is missing, in the recipe's unit — the pack's, for a line that gives the size of a pack. `null` unless `short` with an amount to state. |
| `reason` | string \| `null` | A code for why the line is `unknown`; `null` for every other line but one met by tap water, an `enough` whose `basis` is `assumed`: `tap_water_assumed`, or `made_with_water` for a choice ("stock or water") whose other side is not on hand. `line_not_understood`, `amount_unclear`, `linked_recipe_amount`, `linked_recipe_empty`, `past_its_date`, `which_food`, `may_not_match`, `different_form`, `no_amount_in_edibl`, `cannot_compare`, `may_be_short`. |
| `reasonText` | string \| `null` | The same as a sentence for the user, naming the lot as Edibl does: "You have Lurpak Spreadable, but myMeal can't tell which food it is. Choose its food in Edibl." |

Per recipe, beside the unchanged presence fields (`haveCount`, `totalCount`,
`missingCount`, `coverage`, `missing`): `canMake` (every line `enough`),
`shortCount`, `unknownCount`.

## Is it of any use?

**On recipes nobody here had seen: 3 of 12.** That is a reviewer's count, on
twelve recipes written after these rules and against a kitchen with everything
for all of them. It is the figure to expect. The same reviewer's first twelve,
which the rules were changed after, made 7 with plainly named lots and 6 with
branded ones. This repository holds neither set, so no test pins them.

What it does hold is two sets of its own, each against a kitchen that holds
everything for all of it, and both flatter:

- *Twelve* (97 lines, `tests/fixtures/pantry_recipes.py`). The rules were
  written with these in sight, so they flatter.
- *Twenty-four* (186 lines, `tests/fixtures/pantry_recipes_24.py`): British,
  American, Indian, Italian, Mexican and Chinese home cooking, committed before
  the plain-name, brand and herb rules and not changed since. The first pass of
  those rules made 11; the rule for a handful of a herb was added after seeing
  that, so 12 is a fitted figure too.

| Kitchen | the 12 | the 24 before these rules | the 24 |
|---|---|---|---|
| lots named plainly, no food chosen in Edibl | 8 | 3 | **12** |
| lots named plainly, each with its FoodCore food | 8 | 3 | 12 |
| named by brand, `brand` filled in, no food chosen | 8 | 0 | **7** |
| the same, each with its FoodCore food | 8 | 0 | 12 |
| named by brand, `brand` left blank, no food chosen | 0 | 0 | **0** |

- *Twelve more* (75 lines, `tests/fixtures/pantry_recipes_measures.py`), written
  the way American sites and British magazines do and committed before the rules
  for two measures, fat and preparation. They went from 1 to **10**, in all of
  the first four kitchens. The list of preparation clauses was written with
  these lines in sight, so that figure flatters too.

With any one line's lot cut below what the line needs, its recipe
is makeable in none of the first four kitchens: 101, 186 and 75 cuts, 0 wrong. One line nobody
can read withholds a whole recipe, so this is the number to watch, not a rate
per line. A test pins all of it.

What still blocks: a choice ("corn or flour tortillas", "sunflower or vegetable
oil"); something cooked asked for by its raw name or the other way round; meat
bought on the bone against boneless by weight; sauces by the cup that FoodCore
publishes no weight for (oyster sauce, mayonnaise); "bacon" against rashers;
red chilli for green; tomato paste against purée; a second brand in the name
("Arla Cravendale Milk"). (Water no longer does, see below. Assuming it moved
none of these numbers: the one recipe that lists it has other lines that block.)

## Decisions

**A food's plain name, for this question only** (`services/pantry_names.py`).
"250g strong cheddar" and "Mature Cheddar" are both cheddar; `food_resolve` may
not say so, because its canonical names also decide which Food rows a household
gets. Here both sides go through one function that drops words of strength,
grade and plain colour, from closed lists kept *per food*: white sugar is sugar,
white chocolate is not chocolate. Sweetened, smoked, vegan, reduced-fat and
flavoured are on none of them. Milk's fat content is dropped only until a line
names one: "whole milk" is not proved by skimmed. A percentage of fat is dropped
from the line too, and a lot that gives another percentage is not judged;
"fat-free" is 0%. Nor is a lot with any other figure on it: "20% beef mince"
may mean its fat. A line that gives none is not proved by a lot that says "fat"
either, but for milk: any milk is milk, 3% or more is whole milk, and 1.5 to 2%
is semi-skimmed.

**What is done to the food may take several words** ("rinsed until the water runs
clear"). Those are whole clauses from a closed list, between commas, brackets or
"and", and every word of each is written there. So nothing can hide in one:
"mixed with 2 tbsp cream" is not on it, and neither is any word that decides who
may eat something. A test puts thirteen such words in every place of ten lines.

**The brand comes off, and nothing else that looks like one.** Exactly the
product's own `brand`, as whole words, once. Not when nothing would be left
("Marmite"), and not when it says something about the food: a word like
"vegan", another food's name ("Coconut" milk), or one of a short list of makers
of imitations ("Violife Mozzarella" is not mozzarella), alone or as the first
words of a longer brand ("Violife Foods"). The makers with an everyday word for
a name ("Clover") are matched only when that is the whole brand. That list cannot be
complete; a maker it lacks, whose label does not say "vegan" either, is the
known way for this rule to be wrong. No brand recorded, nothing removed.

**Tap water is always there** (`services/tap_water.py`). Nobody records it, and a
recipe that lists it could otherwise never be made. A line that asks for plain
water — cold, warm, boiling, iced, "as needed", "for the pasta" — is `enough` in
any amount, `basis: "assumed"`. So is a choice with water on one side ("water or
stock"); with no stock on hand its `reasonText` says that it would be made with
water, and Home Assistant, the MCP tool and the assistant repeat that. Every word has to be on a closed list, as everywhere else: coconut,
tonic, sparkling, mineral and rose water, water kept from cooking, water by the
bottle and ice are not it, nor is a line with anything else to buy on it. Once
the line says what the water is for, a second number, a food after a comma, or
one it is to cook ("water to cook lentils") is that something else; only "for the
pasta" is not. When in doubt it is listed, in the line's own words: an extra line
costs nothing, a missing one a trip to the shop. It is
*not* on hand: `haveCount`, `coverage` and `missing` are about the pantry and
report it as they always have, so `canMake` can now be true with a coverage
below 1. Nor is there any to buy: a shopping list built from a recipe or a plan,
and the plan Edibl is told of, leave such a line out ("water or stock" stays:
somebody may want the stock). The assistant and the MCP tool leave it out of a
list too, unless told that the person asked for it by name. What a person adds
by hand is kept, and the recipe shows its line as ever.

**Every `unknown` says why.** A code for programs, and a sentence that names the
lot and, where there is one, the thing to do. The matcher writes it once; the
MCP tool, the assistant and the Home Assistant sentence only repeat it.

**Identity first, name as fallback.** An ingredient and a lot are the same food
when foodcore names the ingredient's food and the lot carries the *same key from
the same snapshot*. A key is a provider id a rebuilt dataset may re-point, so the
pair `(key, version)` is what is compared; a different or absent version is not
evidence and the lot is matched by name instead. Every ingredient reports which
it was (`matchedOn: identity | name`), weakest link wins: one name-matched lot in
the supply makes the line a name match.

**The ingredient's identity is the one it is weighed with — where it has
one.** `food_reference.food_identity` goes through what `grams_per` already
resolves with (foodcore's resolver, then its household vocabulary). No second
resolver. It is deliberately *stricter* in one respect: myMeal's canonical name
may stand in for the written one only when canonicalising dropped nothing but
preparation and grade ("unsalted butter, softened"). A line that lost a
**variety** word — "vegan butter", "goat milk", "runny honey" — must resolve as
written or it has no identity. Those are weighed as their head noun, which is
near enough for a weight; it is not enough to say a jar keyed as butter *is*
vegan butter, and the rule that drops "vegan" is the rule that drops "runny".
The cost is real and accepted: "2 tbsp runny honey" does not find a keyed jar
called "Clear Blossom", and is reported missing rather than guessed.

**A differing key is not a veto.** A lot named "Butter" and keyed as unsalted
butter still matches a recipe's "butter" — by name, labelled as such — although
foodcore's vocabulary says bare "butter" is salted. The recipe-side key is a
convention about a word, USDA files near-identical foods under separate ids, and
telling someone with butter that they have none is the worse error. Identity
only ever *adds* matches; the name rule's material boundary ("rice" is not "rice
vinegar") is untouched.

**`enough` needs positive proof, read from the line as written.** It is the one
verdict that tells someone to start cooking. Twice this was built the other way
round — recognise the wordings that state an amount, treat the rest as harmless
— and twice a review found the next wording: "flour, a pound", "eggs (three)",
"200 g butter, plus 50 g for greasing", "1-1/2 cups" read as 1. The hole is
always in the same place: canonicalising a name throws away what follows a comma
and what is in brackets, and amounts live there too. So every word of the raw
line has to be accounted for, by exactly one of:

1. *The one leading amount* — and it must be the amount the row stores: same
   number (within 1%, for a stored 0.33), same unit.
2. *The food's name* — one the lexicon lists; or the very name of a lot it
   matched ("kosher salt" against a lot called "Kosher salt"); or a name
   foodcore gives the food that lot is keyed to. In the last two cases only the
   lots that vouch for the name are counted, and a name holding a number word
   or a measure is never vouched for.
3. *A closed list of harmless words* — how the food is cut, worked or sized
   ("finely chopped", "large"), asides ("to taste", "for the pan", "optional",
   "cut into chunks"), and "about" in front of the amount. "Heaped", "scant"
   and "generous" are not on it: they change what a cup holds. Nor is "hot":
   hot chocolate is not chocolate.

Anything left over — a digit, a number in words, a measure, "plus", a word
nobody here has heard of — and the line is `unknown`. A word missing from the
lists costs a line its verdict; it cannot invent one. The lists live beside the
code that reads them, in `services/inventory.py`, and
`tests/fixtures/pantry_lines.py` is the table of lines and the only right
verdict for each. The row's **note** and **qualifier** are read the same way
when the text does not already hold them: "three" is as much an amount there.
So is a bracket the parser steps over to reach the number: "(plus 500 g for
dusting) 1 g flour".

What follows from it:

- *One amount.* A line with a second one ("1 cup plus 2 tbsp", "3 eggs, plus 1
  for egg wash") is `unknown`; they are never added up, except pounds and ounces
  ("1 lb 4 oz"). A bracket or an "or" that says
  the first amount again is not a second one: "1 cup butter (2 sticks)", "1 lb
  beef, or 450 g". Where the two can be compared they must agree to within 15%
  (the rounding conversions are printed with), or, a weight beside a volume, be
  a density some food could have. **Up to 6% apart, the smaller is compared**:
  that is only how conversions are printed, and a full pack by either measure
  has to do for "8 oz (227 g)", "1 oz (30 g)" and "1 cup (250 ml)". **Further
  apart, a lot has to cover the larger to be enough**: 125 g for "4 oz/125g
  butter". One that covers only the smaller is `unknown`, not short: the 25 g
  pack for "25 g/1 oz" is what that line means. (A pint
  is 473 ml or 568; the millilitres beside it may say either.)
- *A weight beside a cup is what that cook's cup weighs*, and is used instead of
  FoodCore's: "1 cup (110 g) oats" needs 110 g. It has to be between 0.85 and 1.3
  times FoodCore's, where there is one, or the line is `unknown`. (Usual weights
  of a cup of 26 such foods ran from 0.87 to 1.11 of it.) A spoonful of a
  seasoning keeps the bound below: kosher salt weighs half of table salt.
- *A weight beside a bare number* ("2 carrots, about 200g") is a pack size, as in
  the next point. Anything else in brackets there ("1 (dozen) eggs") is not
  allowed.
- *The size of a pack is the amount.* A can has no size of its own, so a weight
  or volume beside one is not the amount again, it is the only amount there is.
  "1 (28 oz) can tomatoes" asks for 28 oz, "2 x 400g tins" for 800 g, and a lot
  held in cans is `unknown`: nothing says how big they are. Times the count;
  and because "2 cans tomatoes (800 g)" does not say whether that is each,
  falling short of a multiple is `unknown`, not `short`. The same goes for any
  measure without a size ("1 stick (113 g) butter").
- *A piece may be named after its food.* "4 garlic cloves" and "2 celery sticks"
  are 4 cloves and 2 sticks (those two and no others), and "juice of 2 lemons"
  asks for two lemons (or limes, or oranges).
- *"Packed" is a measure of its own.* "1 cup packed brown sugar" is weighed by
  FoodCore's own row for a packed cup, and compared with a weight only.
- *A range is compared by its low end* — "2–3 eggs" is satisfied by two — which
  is also what the row stores. One that runs downwards is `unknown`.
- *A mixed number is one number.* "1-1/2 cups" is 1.5, in `parse_line`, so for
  scaling, shopping and weighing too. Only when the hyphen touches both sides
  and no length follows: "2 - 1/2 lb steaks" and "4-1/2 inch thick chops" are
  read as before, a range running downwards, and are `unknown` here. "1.000 g" and "1,000 g" may be one or a
  thousand, and are not an amount to rely on.
- *A unit with no number* ("kg" beside a blank quantity) states an amount.
- *A row with no text at all* proves nothing and is `unknown`.

**A line that states no amount asks only that the food be there.** "Salt, to
taste", "olive oil, for frying", "flour, for dusting": there is no quantity to
fall short of, so having the food satisfies the line. Most real recipes carry
such a line, and treating it as `unknown` meant almost nothing was ever
`canMake`. It is reported as `quantity: "enough"` with `basis:
"no_amount_required"`, so the three states stay three and no consumer is told a
comparison happened; it spends nothing from the lot ledger.

- *What states no amount.* No number and no unit in the row, no leading amount
  in the text, and every word accounted for as above. An article counts as an
  amount ("a lemon"), and so does "whole" ("whole chicken").
- *Grades.* Such a line may also name a grade of a listed food — kosher, sea,
  table, coarse, flaky, cracked, extra virgin — and be satisfied by the plain
  one: having salt is having something to season with. Beside a stated amount
  a grade is not the plain food: a teaspoon of kosher salt is half the salt a
  teaspoon of table salt is. (Except a spoonful of a seasoning, below.)
- *A pinch or a dash is no amount*, up to four of them once scaled. Neither is
  "plus extra for frying" behind an amount: the amount is compared, and the
  extra needs only what that comparison already shows, that there is some.
  "Plus extra" with no purpose, or with a number, is still a second amount.
- *Salt and pepper* is two foods, each looked for, reported as one line with
  the worse of the two verdicts. The list of pairs is closed and holds only
  salt with pepper, black pepper or white pepper; nothing is split on "and".
  What seasons is black or white pepper, or a lot of one word "Pepper" that is
  not counted; "Peppers" is the vegetable. A line that names a colour needs it.
- *A splash or a drizzle* is at most two tablespoons, and *a handful or a small
  bunch* of a listed herb is at most a bunch. A lot that holds that much is
  `enough`; one that holds less is `unknown`, never `short`.
- *Asides need no comma.* "Salt to taste" is on hand wherever "salt, to taste"
  is. This is the one change to which lots a line matches by name, and so to
  the presence fields; it only ever adds matches.
- *What having it means.* At least one lot the line's words are proved to name
  — by identity or by name, a presence-only lot included — that is not a
  confident zero and not of Edibl's kind `unknown` ("we don't even know if we
  have it"). Only zeros: `short`. Only zeros and unknown-kind lots: `unknown`.
  An Edibl too old to send `quantityKind` cannot say `unknown`, so its lots
  count unless they are zero.

Not on hand, the line is missing like any other.

*Lines known to stay `unknown`, or missing, that a cook would call fine:*
"neutral oil", "ice water", "steamed rice" and "crusty bread" against the plain
food (not on the list of grades); "3 eggs, plus 1 for egg wash" with a dozen in
the box; "100 g kosher salt" against salt; "4 rashers bacon". Of 62 no-amount
lines collected from real recipes, 6 are held back by a pantry of plain foods
and none by one that stocks exactly what the line names.

**A spoonful of a seasoning is compared by a bound.** "2 tbsp curry powder"
against a jar in grams has no answer: USDA publishes no weight for it. For a
closed list of seasonings (`_SEASONINGS`), and up to 30 ml, the spoonful is
taken to weigh 1.5 g per ml. The heaviest seasoning USDA SR Legacy 2018-04
publishes by the spoon is table salt, 6 g to the teaspoon: 1.22 g/ml; tomato
paste is 1.08, prepared mustard 1.01, the heaviest spice 0.75. So the error can
only be towards needing more, and a shortfall found this way is `unknown`, for
that line and any later one that draws on the same lot. Foods also kept fresh or
whole under one name (ginger, coriander, cardamom) are compared so only when the
line says ground and the lot does too, and nothing else ever is. FoodCore's own weight is used where it has
one.

**The lot's own words are accounted for too.** A name is matched with its
variety dropped, so "Hot chocolate" is on hand as chocolate, "Tonic water" as
water and "Vegan cheddar" as cheddar. Such a lot is on hand and *not judged*
unless the line says the word too, or the lot carries the FoodCore key of the
line's food, or the word is harmless: a grade of that food (above), preparation, or a short
list of labels. "Mashed" and "ground" are not harmless: potatoes are not mash,
and ground almonds are not almonds, in either direction. Nothing here can tell
an unrecorded brand from a variety, so "Lurpak Butter" with no `brand` is held
back like "vegan butter". The other way round is checked as
well: "2 spring onions" matches a lot of onions by name, as it always has, and
is not compared with it.

**A linked recipe is scaled only by an amount its whole row agrees on.** The
expansion multiplies by the number column and reads a blank as 1. The row's
line and note are read the same way as any other: with the recipe's name taken
off, what is left has to be that same number of whole batches or harmless. "2
batches Dough" with nothing in the column, "Dough x2", "make double", "3 cups
Dough" make the multiplier a guess, and every line reached through it `unknown`.
A linked recipe with no ingredients is a line of its own, `unknown`; the
expansion replaced it with nothing, and the recipe around it looked complete.

**Three states; `unknown` is never `enough`.** Per ingredient: `enough`,
`short` (with `shortBy` in the recipe's unit), or `unknown`. A recipe is
`canMake` only when every line is `enough`. For a line that states an amount,
`unknown` is chosen over a guess for:

- a line with any word left unexplained (above), which covers an amount in
  words, in the wrong place, or stated twice;
- an amount that is stated and not usable (not finite, or negative);
- a lot with no number (an Edibl presence / unknown lot);
- any lot whose amount is not a finite, non-negative number;
- a unit with no base against anything but the very same unit (a can is not a
  tin, a count, or 400 g);
- a count against a weight or volume — foodcore labels every per-item weight an
  estimate;
- a bare count where the number does not count the food itself: "3 rashers
  bacon", "2 dozen eggs", "1 loaf bread" — the measure is
  a word left over. A unit of the household's own ("punnet", "dozen") is the
  row's unit when it stands right behind the number, and compares with a lot in
  that very unit only;
- a row whose text opens with another amount than the one it stores: the
  quantity is 2, the unit is blank, and the display says "2 lb potatoes", or
  one of the two was edited alone. And a number followed by `%` is not an
  amount at all — "2% milk" does not ask for two milks;
- a lot matched **by name** whose name declares a different state than the
  line (dried, cooked, canned, frozen, powdered…). The name rule drops those
  words, which is right for "do I have it" and wrong for "do I have enough":
  150 g of mushrooms is not 100 g of dried mushrooms. On hand, amount unjudged.
  This check is separate from the list of harmless words and still applies to
  the ones on it: "dried" and "cooked" are *explained* there, not ignored here.
  A state declared only by the row's note is asked of keyed lots as well.
  The words are the weighing seam's own list plus the spellings a pantry is
  labelled with (sundried, precooked, microwave, leftover, roast, baked,
  pickled, crystallised, dry) — read only when two names are compared, because
  in the seam's list they would stop `grams_per` weighing "1 cup dry lentils";
- a food kept fresh and dried under one name (`pantry_names.another_form`),
  whether the lot was matched by name or by key. Where the plain name always
  means the dried one (pasta and its shapes, egg and rice noodles, breadcrumbs,
  bay leaves, mixed herbs), it counts as saying "dried". Where it does not say
  (herbs, yeast, other noodles, filled pasta, dates, figs, tuna...), a line that
  names a form needs a lot that names the same one, and a line that names none
  needs a lot that names none — or a fresh one, for a line that is chopped, torn
  or by the bunch. The lot says it with its name, by being counted in bunches,
  or, for "dried" only, with its key: foodcore keys any "Thyme" to the fresh
  one, so that word is nobody's. Oregano, thyme, sage, rosemary and marjoram are
  the exception: their plain name is near enough for a line that says "dried",
  unless the name or the unit says bunch, sprig, chilled, living, potted or
  plant, which is fresh, or pot, which may be either. Every other plain name
  means the fresh food;
- a lot matched **by name** whose name is silent and whose *key* is not: a lot
  called "Rice" and keyed, in this snapshot, to "Rice, white, long-grain,
  cooked" is not 200 g of the rice the line means. The key is not a veto (see
  above) and is still evidence of which rice the amount is of. Only a state
  the key declares and the line does not counts; a differing key that declares
  none ("Butter, without salt") changes nothing;
- a food whose every matched lot is past its `expiresAt`. Expired lots are on
  hand — presence is what it always was — and are left out of every sum: with
  some in date and some not, the line is judged on the ones in date. A lot is
  expired the day after its date; a date that cannot be read is no date;
- every ingredient reached through a component row whose multiplier is a guess
  (above);
- an amount that stops being a finite number once scaled by a component;
- mass against volume when foodcore cannot name the ingredient's food, or names
  it and publishes no weight for the measure, or there is no dataset — but for
  a spoonful of a seasoning (above). **The
  hand-written density table and learned conversions are not consulted** — they
  are good enough for a weight readout and are not evidence here;
- a shortfall that includes any lot that could not be compared (the countable
  total is a floor, not a fact);
- every cross-unit comparison against an Edibl too old to send `baseQuantity`.

**myMeal never converts an Edibl amount between units.** It reads Edibl's own
`baseQuantity`, or compares unit-for-unit by exact string. So there is no second
copy of Edibl's unit table here, and `canonical_unit` — which reads "c" as cup —
is never applied to a pantry unit. Mass↔volume is crossed only through
`food_reference.grams_per_for_key`, using the *ingredient's* identity and one
factor per lot (foodcore's two directions do not always invert — Edibl ADR-0006).

**Several lots are one supply, spent once.** Lots of the same food add up across
units and dimensions. Within one recipe a per-lot ledger stops two lines (200 g
of flour for the dough, 100 g for dusting) each being told there is enough of
the same 250 g bag. Recipes do not compete with each other.

**Ranking.** What can be made outright (`canMake`); then the most of the
recipe on hand (`coverage`, descending — the order this list has always had);
then the fewest lines `short`; then the fewest `unknown`; then the smallest
total shortfall (each short line's missing fraction, 1 for a line not on
hand); then name, then id. Coverage leads among recipes that cannot be made
for two reasons. Counting what is missing first favours short recipes: "Toast"
with nothing on hand is one line from done and outranked a cake with ten of
its twelve lines weighed out. And it keeps a recipe that cannot be made where
it sat before amounts were compared, so against an Edibl that sends neither
new field the order is the old one (ties within one coverage, which used to
fall in arrival order, are now settled by the later terms). Among recipes
equally on hand, an amount nobody could check ranks above one proven a gram
short: the first might be makeable, the second is known not to be.
Deterministic for any input order.

**A stock response that cannot be used is refused whole.** `get_stock` never
raises into a request. A body that is not a stock response (not an object,
`items` not a list, nesting too deep to parse) is "unavailable", in this
module's own words and with nothing of the body repeated. So is one of more
than **5,000 lots** or **32 MiB**: every consumer walks the whole list, and
this one walks it against every recipe. A household pantry is a few hundred
lots at about 1.4 kB each, so both limits sit an order of magnitude past a
large one. Refused rather than truncated — whatever fell off the end would be
reported as missing — and the reason is logged and shown. The byte limit is
checked on the body the HTTP client has already read, before parsing: it
bounds the work done on a response, not the download.

**Existing fields keep their meaning.** `haveCount`, `totalCount`,
`missingCount`, `coverage` and `missing` still count presence. More lines are
present than before, never fewer: a food the lexicon does not list is matched
with its amount off ("4 salmon fillets" is on hand as "Salmon fillets"), garlic
cloves as garlic, and salt and pepper when both are. A linked recipe with no
ingredients is now counted, and missing. `canMake`,
`shortCount`, `unknownCount` and `ingredients[]` are added beside them.

## How it degrades

| Situation | Result |
|---|---|
| Edibl unreachable / 401 / 500 / not JSON | Unchanged: `ediblAvailable: false`, no ranking. |
| Old Edibl (no `foodIdentity`, no `baseQuantity`) | Name matching and presence fields exactly as before. A stated amount is `unknown` unless the lot is in the recipe's very own unit (a line that states none is still satisfied by having the food), and nothing can be made outright on amounts alone, so the order is coverage first, as it was. foodcore is not consulted at all. |
| Old myMeal, new Edibl | Reads the four fields it always read; the new ones are ignored. |
| No foodcore dataset, or a food it refuses | No identity → name match; mass↔volume → `unknown`. |
| Lot keyed against another snapshot | Not an identity → name match. |
| Malformed `foodIdentity` / `baseQuantity` (wrong type, NaN, a 400-digit integer) | Dropped by the client; the row is otherwise used. Never a 500. |
| A row that is not an object, or has no string name | Skipped; the rest is used. |
| A body that is not a stock response (a list, a string, `items` not a list, nesting too deep to parse) | `ediblAvailable: false`, "Edibl answered, but its stock response was not in the expected form." Never a 500. |
| More than 5,000 lots, or more than 32 MiB | `ediblAvailable: false`, "Edibl answered, but its stock is too large to use (N lots; the limit is 5000)." Nothing is ranked against part of a pantry. |
| An empty body (`null`, `{}`) | An empty pantry, as before. |

## Consequences

- **+** A keyed product matches whatever it is called, and "do I have enough"
  is answered where it honestly can be.
- **−** Resolving an ingredient's identity is a dataset scan the first time a
  food is seen (≈6–10 ms), and a kitchen writes one food a hundred ways. Two
  things keep the cost with the food rather than the line or the pantry, both
  read off one in-memory index of foodcore's names (token → foods, built with
  foodcore's own tokeniser; ≈0.1 s and ≈1.4 MB per dataset): a line no food's
  name covers is looked up under its canonical name — the step the seam would
  have fallen back to — so the memo holds one entry per food; and "could this
  line be a key some lot carries" is a set intersection, not a loop over the
  keys. The index decides nothing; tests compare every answer with and without
  it. foodcore has no public way to list its foods, so the index reads the
  dataset file's `food` table under a schema-version guard — another version
  means no index and the slower, identical path. Weighing is still paid only
  when a mass↔volume pair turns up. Names are remembered between
  recipes and requests (`lru_cache`, bounded). Measured warm on the shipped
  dataset, in one run on a busy machine: 500 recipes (4,958 distinct lines)
  against 500 lots, 1.9 s (`main`: 2.2 s); 100 recipes against 540 lots with 531 distinct keys,
  0.4 s (0.5 s). The first large request after a start takes about 4 s (2 to 3 s on `main`).
- **−** Identity is narrower than a cook would like (see above), and the name
  rule still treats a variety as the same food: "vegan butter" against a lot
  *named* "Butter" is a name match, as it always was, though its amount is not
  compared. Nor is yield modelled: 200 g of *pitted* cherries is compared with 200 g of
  cherries.
- **−** A quantity sent as text that is more than one plain number ("2 dozen",
  "2,5", "three") is kept in the row's **line** (`display`), because the column
  holds a number and the row would otherwise read as two eggs. A line that says
  it already is left alone, one that opens with another amount gets it behind a
  comma, and a save with no room for it is refused with a 422. A unit in the
  amount box ("500 g") fills an empty unit. The note is the author's and is
  never touched.
- **−** The recipe editor never writes a line again from its fields, because
  the fields hold less than the line and what they lack was lost ("2 dozen
  eggs, beaten" became "2 egg"). One function builds the row of every line that
  comes from the API, a version, a parser or a model
  (`ingredientToRow` in `frontend/src/utils/ingredientEdit.js`). It finds each
  field in the line, and an edit replaces those words where they stand. When a
  field cannot be found, or an amount stands where no box shows it, the row is
  not split: its text is the line, it says so, and it is parsed again on save
  if it was edited. That costs some lines their boxes ("4 spring onions" linked
  to "green onion", "2 x 400g tins tomatoes"). A recipe is
  read with a GET, which adds a weight to a line ("2 cups flour (250 g)") or
  scales it, so each row also carries `stored`, the line and number as they are
  in the database, and that is what the editor edits.
  `tests/test_editor_grid.py` runs the reviewed lines and a sample of the rest
  of the test corpora through every way in and every single-field edit, twice.
  Three of its cells may turn a "no" into a "yes" without the amount box being
  touched, because the edit does change what is asked for: a new unit, a new
  food, and a note typed over that held the amount or the state ("or 900 g",
  "dried").
  An amount typed into the *food* field in brackets, beside a line that states
  none, is still dropped on save and cannot be seen here.
- **−** Against an old Edibl most stated amounts are `unknown`, so only a
  recipe that states none (or whose lots are in its very own units) is
  `canMake`. That is the honest answer, and it clears when Edibl is updated.
- **Not done:** "use it up" still matches by name only.
  An expired lot still counts as on hand in the presence fields. Lot claiming within a recipe is
  first-lot-first, which can report `unknown` or `short` where a cleverer
  allocation would prove enough — pessimistic, never optimistic.
