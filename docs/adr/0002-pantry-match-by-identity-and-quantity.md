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
| `basis` | `"compared"` \| `"no_amount_required"` \| `null` | Why `quantity` is what it is. `compared`: amounts were compared (`enough` or `short`). `no_amount_required`: the line states no amount ("salt, to taste") and the food is on hand — `enough` with nothing compared; it does not count toward `unknownCount` and does not block `canMake`. `null`: nothing was compared (`unknown`, or not on hand). |
| `shortBy` | `{quantity: number, unit: string}` \| `null` | How much is missing, in the recipe's unit. `null` unless `short` with an amount to state. |

Per recipe, beside the unchanged presence fields (`haveCount`, `totalCount`,
`missingCount`, `coverage`, `missing`): `canMake` (every line `enough`),
`shortCount`, `unknownCount`.

## Decisions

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

**A line that states no amount asks only that the food be there.** "Salt, to
taste", "olive oil, for frying", "flour, for dusting": there is no quantity to
fall short of, so having the food satisfies the line. Most real recipes carry
such a line, and treating it as `unknown` meant almost nothing was ever
`canMake`. It is reported as `quantity: "enough"` with `basis:
"no_amount_required"`, so the three states stay three and no consumer is told a
comparison happened; it spends nothing from the lot ledger. Two things are said
exactly, because presence standing in for an amount is the easiest way for this
feature to lie:

- *What states no amount.* Not "no number was parsed". The line must have no
  numeral anywhere ("a 400g tin of tomatoes", "juice of 1 lemon" state one the
  parser did not structure) **and its text must be the food and nothing else**
  — nothing dropped on the way to the canonical name but preparation and
  grade. "Two dozen eggs", "a pound of butter", "half a lemon", "cup of sugar"
  carry their amount in words; those words are exactly what canonicalising
  drops, so the same test that decides whether a bare number counts the food
  decides this. A stated amount that cannot be read is `unknown`. The price:
  a variety word reads the same way, so "sea salt, to taste" is `unknown`.
- *What having it means.* At least one matched lot — by identity or by name, a
  presence-only lot included — that is not a confident zero and not of Edibl's
  kind `unknown` ("we don't even know if we have it"). Only zeros: `short`.
  Only zeros and unknown-kind lots: `unknown`. An Edibl too old to send
  `quantityKind` cannot say `unknown`, so its lots count unless they are zero.

Not on hand, the line is missing like any other.

**Three states; `unknown` is never `enough`.** Per ingredient: `enough`,
`short` (with `shortBy` in the recipe's unit), or `unknown`. A recipe is
`canMake` only when every line is `enough`. For a line that states an amount,
`unknown` is chosen over a guess for:

- an amount that is stated and not usable (not finite, negative, or written in
  the text and never structured);
- a lot with no number (an Edibl presence / unknown lot);
- any lot whose amount is not a finite, non-negative number;
- a unit with no base against anything but the very same unit (a can is not a
  tin, a count, or 400 g);
- a count against a weight or volume — foodcore labels every per-item weight an
  estimate;
- a bare count where the number does not count the food itself: "3 rashers
  bacon", "2 dozen eggs", "1 loaf bread", "1 14oz can tomatoes". The text must
  *be* the food — nothing dropped but preparation and grade, and a name the
  lexicon knows or the ingredient's own food row carries;
- a number with no unit beside it when the line's own text disagrees: the
  stored quantity is 2, the unit is blank, and the display says "2 lb
  potatoes" (a unit the row lost), or the food box says "kg flour", or the
  text reads another number. And a number followed by `%` is not an amount at
  all — "2% milk" does not ask for two milks;
- a lot matched **by name** whose name declares a different state than the
  line (dried, cooked, canned, frozen, powdered…). The name rule drops those
  words, which is right for "do I have it" and wrong for "do I have enough":
  150 g of mushrooms is not 100 g of dried mushrooms. On hand, amount unjudged.
  The words are the weighing seam's own list plus the spellings a pantry is
  labelled with (sundried, precooked, microwave, leftover, roast, baked,
  pickled, crystallised, dry) — read only when two names are compared, because
  in the seam's list they would stop `grams_per` weighing "1 cup dry lentils";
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
- every ingredient reached through a component row whose unit does not count
  whole batches ("3 cups stock"). The expansion reads such a row as 1× and
  documents that as a guess — the sub-recipe's yield is not recorded;
- an amount that stops being a finite number once scaled by a component;
- mass against volume when foodcore cannot name the ingredient's food, or names
  it and publishes no weight for the measure, or there is no dataset. **The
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
`missingCount`, `coverage` and `missing` still count presence. `canMake`,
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
  when a mass↔volume pair turns up. Measured warm on the shipped dataset: 500
  recipes (4,958 distinct lines) against 500 lots, 1.5 s — the name-and-
  presence matcher it replaces took 1.95 s before `normalize` stopped
  re-folding its seed list on every call, and takes 0.34 s after; 100 recipes
  against 540 lots with 531 distinct keys, 0.6 s.
- **−** Identity is narrower than a cook would like (see above), and the name
  rule still treats a variety as the same food: "vegan butter" against a lot
  *named* "Butter" is a name match whose amount is compared, as it always was
  a presence match. Preparation words the lexicon calls grade ("ground",
  "fresh") are not states, so fresh ginger against ground ginger compares too.
- **−** Against an old Edibl most stated amounts are `unknown`, so only a
  recipe that states none (or whose lots are in its very own units) is
  `canMake`. That is the honest answer, and it clears when Edibl is updated.
- **Not done:** "use it up" still matches by name only. Non-food lots still
  match by name and their amounts are compared: "Dishwasher salt" is salt to
  the name rule, as it always was for presence — a known limitation, and one
  an identity on the lot does not fix, because a name match does not need one.
  An expired lot still counts as on hand in the presence fields. Lot claiming within a recipe is
  first-lot-first, which can report `unknown` or `short` where a cleverer
  allocation would prove enough — pessimistic, never optimistic.
