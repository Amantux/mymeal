"""Ingredient lines as people write them, and what "what can I cook" may say.

One table, read by ``tests/test_pantry_lines.py``. Each row is a line, the
stock it is judged against, and the ONLY verdict that is right for it. The
point of keeping them in one place: every wrong "you can make this" this
feature has given came from a phrasing nobody had thought of, so the phrasings
are written down, and a new one costs a row here rather than a new rule.

Verdicts:

* ``ENOUGH``  — compared, and there is enough.
* ``HELD``    — the line asks for no amount and the food is there.
* ``SHORT``   — compared, and there is not enough.
* ``EMPTY``   — the line asks for no amount and every lot of the food is empty.
* ``UNKNOWN`` — on hand, amount not judged. Never ``canMake``.
* ``ABSENT``  — not on hand at all.

Each is ``(onHand, quantity, basis)`` as the matcher reports them.

Stock is ``(name, amount, unit)``: ``g``, ``ml`` and ``count`` are lots Edibl
measured in that dimension; ``presence`` is a lot it only knows is there; any
other unit is a lot in the household's own unit ("can", "cup"), which can be
compared with a line in that same unit and nothing else.
"""

ENOUGH = (True, "enough", "compared")
HELD = (True, "enough", "no_amount_required")
SHORT = (True, "short", "compared")
EMPTY = (True, "short", None)
UNKNOWN = (True, "unknown", None)
ABSENT = (False, "short", None)

EGG = [("Eggs", 1, "count")]
FLOUR = [("Flour", 10, "g")]
BUTTER = [("Butter", 5, "g")]
MILK = [("Milk", 5, "ml")]

# --------------------------------------------------------------------------
# An amount the parser does not read is still an amount. Every line here asks
# for far more than the stock holds, in words or in a place the number is not
# looked for; each was once, or could be, reported as makeable.
# --------------------------------------------------------------------------
AMOUNT_NOT_AT_THE_FRONT = [
    # after a comma
    ("flour, a pound", FLOUR, UNKNOWN),
    ("flour, five hundred grams", FLOUR, UNKNOWN),
    ("flour, 500g", FLOUR, UNKNOWN),
    ("flour, 500 g", FLOUR, UNKNOWN),
    ("eggs, 12", EGG, UNKNOWN),
    ("eggs, three", EGG, UNKNOWN),
    ("eggs, two dozen", EGG, UNKNOWN),
    ("eggs, a dozen, beaten", EGG, UNKNOWN),
    ("butter, a stick", BUTTER, UNKNOWN),
    ("milk, two cups", MILK, UNKNOWN),
    ("sugar, one cup", [("Sugar", 5, "g")], UNKNOWN),
    ("onions, two", [("Onions", 1, "count")], UNKNOWN),
    ("onions, a couple", [("Onions", 1, "count")], UNKNOWN),
    ("garlic, four cloves", [("Garlic", 1, "count")], UNKNOWN),
    ("chicken breasts, four", [("Chicken breast", 1, "count")], UNKNOWN),
    ("lemon, half", [("Lemon", 0.1, "count")], UNKNOWN),
    ("parsley, a handful", [("Parsley", 1, "g")], UNKNOWN),
    # in brackets
    ("flour (a kilo)", FLOUR, UNKNOWN),
    ("flour (500 g)", FLOUR, UNKNOWN),
    ("eggs (three)", EGG, UNKNOWN),
    ("eggs (3)", EGG, UNKNOWN),
    ("eggs (a dozen)", EGG, UNKNOWN),
    ("large eggs (four)", EGG, UNKNOWN),
    ("butter (one stick)", BUTTER, UNKNOWN),
    ("butter (half a pound)", BUTTER, UNKNOWN),
    ("milk (one pint)", MILK, UNKNOWN),
    ("onions (a few)", [("Onions", 1, "count")], UNKNOWN),
    # in words, at the front
    ("three eggs", EGG, UNKNOWN),
    ("four large eggs", EGG, UNKNOWN),
    ("two dozen eggs", EGG, UNKNOWN),
    ("a dozen eggs", EGG, UNKNOWN),
    ("half a dozen eggs", EGG, UNKNOWN),
    ("a couple of eggs", EGG, UNKNOWN),
    ("a few eggs", EGG, UNKNOWN),
    ("several eggs", EGG, UNKNOWN),
    ("a pound of flour", FLOUR, UNKNOWN),
    ("half a kilo of flour", FLOUR, UNKNOWN),
    ("a stick of butter", BUTTER, UNKNOWN),
    ("a knob of butter", BUTTER, UNKNOWN),
    ("a pint of milk", MILK, UNKNOWN),
    ("a splash of milk", MILK, UNKNOWN),
    ("a pinch of salt", [("Salt", 1, "g")], UNKNOWN),
    ("pinch of salt", [("Salt", 1, "g")], UNKNOWN),
    ("a handful of parsley", [("Parsley", 1, "g")], UNKNOWN),
    # an article IS an amount: one whole one
    ("an onion", [("Onion", 0.25, "count")], UNKNOWN),
    ("a lemon", [("Lemon", 5, "g")], UNKNOWN),
    ("a whole chicken", [("Chicken", 50, "g")], UNKNOWN),
    ("whole chicken", [("Chicken", 50, "g")], UNKNOWN),
    # a measure the units table does not know, behind a number
    ("2 dozen eggs", [("Eggs", 2, "count")], UNKNOWN),
    ("1 dozen eggs", EGG, UNKNOWN),
    ("1 pack eggs", EGG, UNKNOWN),
    ("3 of eggs", [("Eggs", 3, "count")], UNKNOWN),
    ("3 rashers bacon", [("Bacon", 3, "count")], UNKNOWN),
    ("2 punnets strawberries", [("Strawberries", 2, "count")], UNKNOWN),
    ("1 heaped tbsp flour", [("Flour", 1, "count")], UNKNOWN),
    ("2 heaped cups flour", [("Flour", 2, "cup")], UNKNOWN),
    ("1 cup packed brown sugar", [("Brown sugar", 1, "cup")], UNKNOWN),
    # the number is somewhere the parser does not look
    ("juice of 2 lemons", [("Lemons", 1, "count")], UNKNOWN),
    ("butter 100g", BUTTER, ABSENT),          # no food is called that
    ("2% milk", [("Milk", 2, "count")], UNKNOWN),
    ("1% milk", [("Milk", 1, "count")], UNKNOWN),
    # one, or a thousand
    ("1.000 g flour", FLOUR, UNKNOWN),
    ("1,000 g flour", FLOUR, ABSENT),
    ("1.000 eggs", EGG, UNKNOWN),
    # A lot can vouch for a name the lexicon does not list — not for one that
    # holds an amount, however the lot is labelled.
    ("two dozen eggs", [("Two dozen eggs", 2, "count")], UNKNOWN),
    ("stick butter", [("Stick butter", 5, "g")], UNKNOWN),
]

# --------------------------------------------------------------------------
# A second amount. The first is read and the row stores it; the line asks for
# both. They are not added up — nothing says they may be — so the line is not
# judged. A bracket that only says the first amount again is not a second one.
# --------------------------------------------------------------------------
SECOND_AMOUNT = [
    ("200 g butter, plus 50 g for greasing", [("Butter", 200, "g")], UNKNOWN),
    ("2 cups flour, plus 1/2 cup for dusting", [("Flour", 2, "cup")], UNKNOWN),
    ("1 lb 4 oz butter", [("Butter", 454, "g")], UNKNOWN),
    ("1 cup plus 2 tbsp milk", [("Milk", 237, "ml")], UNKNOWN),
    ("3 eggs, plus 1 for egg wash", [("Eggs", 3, "count")], UNKNOWN),
    ("1 kg 500 g flour", [("Flour", 1000, "g")], UNKNOWN),
    ("2 eggs, 3 yolks", [("Eggs", 2, "count")], UNKNOWN),
    ("2 eggs [plus 3]", [("Eggs", 2, "count")], ABSENT),
    ("2 eggs, plus 4 for glazing", [("Eggs", 2, "count")], UNKNOWN),
    ("1 egg (plus 5 for glazing)", EGG, UNKNOWN),
    ("1 egg, plus one more for the wash", EGG, UNKNOWN),
    ("1 egg, plus another for brushing", EGG, UNKNOWN),
    ("1 cup (or 2) milk", [("Milk", 237, "ml")], UNKNOWN),
    ("1 cup milk, or more as needed", [("Milk", 237, "ml")], UNKNOWN),
    ("200 g flour, plus extra for dusting", [("Flour", 200, "g")], UNKNOWN),
    ("200 g flour, plus more for dusting", [("Flour", 200, "g")], UNKNOWN),
    ("200 g flour and a little more", [("Flour", 200, "g")], ABSENT),
    ("200 g flour (50 g for the roux)", [("Flour", 200, "g")], UNKNOWN),
    ("200 g flour (plus 50 g)", [("Flour", 200, "g")], UNKNOWN),
    # in front of the first: the parser steps over a bracket to reach a number
    ("(plus 500 g for dusting) 10 g flour", FLOUR, UNKNOWN),
    ("(two dozen) 1 egg", EGG, UNKNOWN),
    ("(12) 1 egg", EGG, UNKNOWN),
    ("About (three) 1 egg", EGG, UNKNOWN),
    ("(per person) 1 egg", EGG, UNKNOWN),
    ("(optional) 1 egg", EGG, ENOUGH),
    # behind a bare count a bracket is a pack size, a multiplier or more eggs
    ("1 (dozen) eggs", EGG, UNKNOWN),
    ("1 (6-pack) eggs", EGG, UNKNOWN),
    ("6 (3 pairs) eggs", [("Eggs", 6, "count")], UNKNOWN),
    ("4 (150 g) chicken breasts", [("Chicken breast", 4, "count")], UNKNOWN),
    ("1 x 400g tin tomatoes", [("Tomatoes", 1, "tin")], UNKNOWN),
    # ...and the brackets that are NOT a second amount
    ("1 cup butter (2 sticks)", [("Butter", 1, "cup")], ENOUGH),
    ("1 cup butter (2 sticks)", [("Butter", 0.5, "cup")], SHORT),
    ("2 (400 g) cans tomatoes", [("Tomatoes", 2, "can")], ENOUGH),
    ("2 (400 g) cans tomatoes", [("Tomatoes", 1, "can")], SHORT),
    ("1 (14 oz) can tomatoes", [("Tomatoes", 1, "can")], ENOUGH),
    ("1 lb beef (450 g)", [("Beef", 500, "g")], ENOUGH),
    ("1 lb beef (450 g)", [("Beef", 400, "g")], SHORT),
    ("1 lb beef, or 450 g", [("Beef", 500, "g")], ENOUGH),
    ("1 lb (450 g) beef", [("Beef", 500, "g")], ENOUGH),
    ("1 cup (250 ml) milk", [("Milk", 1, "cup")], ENOUGH),
    ("1 stick (113 g) butter", [("Butter", 1, "stick")], ENOUGH),
    ("200 g (7 oz) flour", [("Flour", 200, "g")], ENOUGH),
    ("2 cups flour (250 g)", [("Flour", 2, "cup")], ENOUGH),
    # ...unless the two can be compared and are not the same amount
    ("200 g butter (250 g)", [("Butter", 200, "g")], UNKNOWN),
    ("1 lb beef (900 g)", [("Beef", 454, "g")], UNKNOWN),
    # ...or the bracket is itself a range, or two amounts
    ("1 lb beef (450-900 g)", [("Beef", 454, "g")], UNKNOWN),
    ("1 lb beef (450 g or 2 lb)", [("Beef", 454, "g")], UNKNOWN),
    ("1 cup milk (2 cups)", [("Milk", 1, "cup")], UNKNOWN),
    ("1 cup (500 ml) milk", [("Milk", 1, "cup")], UNKNOWN),
    ("1 lb beef, or 900 g", [("Beef", 454, "g")], UNKNOWN),
    ("1 g rice, or 500 g", [("Rice", 1, "g")], UNKNOWN),
    # a weight beside a volume: one amount only if some food is that dense
    ("1 tbsp honey (21 g)", [("Honey", 1, "tbsp")], ENOUGH),
    ("1 cup basil (20 g)", [("Basil", 1, "cup")], ENOUGH),
    ("2 cups flour, or 250 g", [("Flour", 2, "cup")], ENOUGH),
    ("1 g rice (2 cups)", [("Rice", 1, "g")], UNKNOWN),
    ("1 g rice, or 2 cups", [("Rice", 1, "g")], UNKNOWN),
    ("1 tsp salt (500 g)", [("Salt", 1, "tsp")], UNKNOWN),
    # ...and behind a bare number an "or" is no more a conversion than a
    # bracket is
    ("1 egg, or 500 g", EGG, UNKNOWN),
    ("2 eggs, or 100 g", [("Eggs", 2, "count")], UNKNOWN),
]

# --------------------------------------------------------------------------
# "1-1/2" is one and a half. A range is its low end.
# --------------------------------------------------------------------------
FRACTIONS_AND_RANGES = [
    ("1-1/2 cups flour", [("Flour", 1, "cup")], SHORT),
    ("1-1/2 cups flour", [("Flour", 1.5, "cup")], ENOUGH),
    ("2-1/2 lb potatoes", [("Potatoes", 908, "g")], SHORT),
    ("2-1/2 lb potatoes", [("Potatoes", 1200, "g")], ENOUGH),
    ("1-½ cups milk", [("Milk", 1, "cup")], SHORT),
    ("1 - 1/2 cups milk", [("Milk", 1, "cup")], SHORT),
    ("1–½ cups milk", [("Milk", 1, "cup")], SHORT),
    ("1 1/2 cups milk", [("Milk", 1, "cup")], SHORT),
    ("1½ cups milk", [("Milk", 1.5, "cup")], ENOUGH),
    ("2-3 eggs", [("Eggs", 2, "count")], ENOUGH),
    ("2-3 eggs", EGG, SHORT),
    ("2 to 3 eggs", [("Eggs", 2, "count")], ENOUGH),
    ("1/2-1 cup milk", [("Milk", 0.5, "cup")], ENOUGH),
    ("1 1/2 - 2 cups milk", [("Milk", 1.5, "cup")], ENOUGH),
    ("1 1/2 - 2 cups milk", [("Milk", 1, "cup")], SHORT),
    ("3 to 1 eggs", [("Eggs", 3, "count")], UNKNOWN),      # runs downwards
    ("1 or 2 eggs", EGG, UNKNOWN),
    ("two or three eggs", EGG, UNKNOWN),
]

# --------------------------------------------------------------------------
# What must KEEP working: a plain amount, with the words people put round it.
# --------------------------------------------------------------------------
PLAIN_AMOUNTS = [
    ("200 g flour", [("Flour", 500, "g")], ENOUGH),
    ("200 g flour", [("Flour", 150, "g")], SHORT),
    ("200g flour", [("Flour", 500, "g")], ENOUGH),
    ("1 kg flour", [("Flour", 1000, "g")], ENOUGH),
    ("1.5 kg potatoes", [("Potatoes", 2000, "g")], ENOUGH),
    ("1.5 kg potatoes", [("Potatoes", 1000, "g")], SHORT),
    ("0.125 l milk", [("Milk", 200, "ml")], ENOUGH),
    ("2 lb potatoes", [("Potatoes", 1000, "g")], ENOUGH),
    ("250 ml milk", [("Milk", 500, "ml")], ENOUGH),
    ("2 eggs", [("Eggs", 6, "count")], ENOUGH),
    ("12 eggs", [("Eggs", 6, "count")], SHORT),
    ("2 large eggs", [("Eggs", 6, "count")], ENOUGH),
    ("2 whole eggs", [("Eggs", 6, "count")], ENOUGH),
    ("About 2 eggs", [("Eggs", 6, "count")], ENOUGH),
    ("approx. 200 g flour", [("Flour", 500, "g")], ENOUGH),
    ("heaping 1 cup flour", [("Flour", 1, "cup")], UNKNOWN),
    ("a generous 1 cup flour", [("Flour", 1, "cup")], UNKNOWN),
    ("2 large eggs, beaten", [("Eggs", 6, "count")], ENOUGH),
    ("2 large eggs, lightly beaten", [("Eggs", 6, "count")], ENOUGH),
    ("2 eggs (optional)", [("Eggs", 6, "count")], ENOUGH),
    ("1 onion, finely chopped", [("Onions", 3, "count")], ENOUGH),
    ("1 large onion, peeled and finely chopped", [("Onions", 3, "count")], ENOUGH),
    ("3 ripe bananas, mashed", [("Bananas", 4, "count")], ENOUGH),
    ("1 lemon, juiced", [("Lemons", 2, "count")], ENOUGH),
    ("1 red bell pepper, diced", [("Red bell pepper", 2, "count")], ENOUGH),
    ("2 cups flour, sifted", [("Flour", 3, "cup")], ENOUGH),
    ("10 g flour, divided", FLOUR, ENOUGH),
    ("1 cup of flour", [("Flour", 3, "cup")], ENOUGH),
    ("2 cups of milk", [("Milk", 1, "cup")], SHORT),
    ("1 cup whole milk", [("Milk", 2, "cup")], ENOUGH),
    ("100 g butter, softened", [("Butter", 250, "g")], ENOUGH),
    ("100 g unsalted butter, at room temperature", [("Butter", 250, "g")], ENOUGH),
    ("100 g cold butter, cubed", [("Butter", 250, "g")], ENOUGH),
    ("400 g chopped tomatoes", [("Tomatoes", 800, "g")], ENOUGH),
    ("1 can chopped tomatoes", [("Tomatoes", 2, "can")], ENOUGH),
    ("2 cloves garlic, minced", [("Garlic", 5, "clove")], ENOUGH),
    ("3 cloves of garlic, crushed", [("Garlic", 2, "clove")], SHORT),
    ("500 g chicken breast, cut into bite-sized pieces",
     [("Chicken breast", 600, "g")], ENOUGH),
    ("500 g potatoes, peeled and cut into chunks",
     [("Potatoes", 1000, "g")], ENOUGH),
    ("150 g grated cheddar", [("Cheddar", 200, "g")], ENOUGH),
    ("250 ml double cream", [("Double cream", 300, "ml")], ENOUGH),
    ("200 g plain flour", [("Plain flour", 500, "g")], ENOUGH),
    ("200 g self-raising flour", [("Self-raising flour", 500, "g")], ENOUGH),
    ("1 tbsp olive oil", [("Olive oil", 500, "ml")], ENOUGH),
    ("1 tbsp oil (optional)", [("Oil", 50, "ml")], ENOUGH),
    ("1 bunch coriander", [("Coriander", 1, "bunch")], ENOUGH),
    ("2 tbsp soy sauce", [("Soy sauce", 150, "ml")], ENOUGH),
    ("1 cup boiling water", [("Water", 2, "cup")], ENOUGH),
    ("1 whole chicken", [("Chicken", 1, "count")], ENOUGH),
    # "Dried" and "cooked" explain a word; they do not make two states of a
    # food one amount. The declared-state check still holds the line back.
    ("200 g cooked rice", [("Rice", 250, "g")], UNKNOWN),
    ("200 g rice, cooked", [("Rice", 250, "g")], UNKNOWN),
    ("100 g dried mushrooms", [("Mushrooms", 150, "g")], UNKNOWN),
    ("100 g mushrooms (dried)", [("Mushrooms", 150, "g")], UNKNOWN),
    ("100 g mushrooms", [("Dried mushrooms", 150, "g")], UNKNOWN),
    ("100 g dried mushrooms", [("Dried mushrooms", 150, "g")], ENOUGH),
    # The leading amount is the one compared, whatever a conversion beside it
    # rounds to: 454 g here, never 450.
    ("1 lb beef (450 g)", [("Beef", 452, "g")], SHORT),
    ("450 g beef (1 lb)", [("Beef", 452, "g")], ENOUGH),
    # A name the lexicon does not list is vouched for by a lot of exactly
    # that name — and by nothing less.
    ("100 g kosher salt", [("Kosher salt", 500, "g")], ENOUGH),
    # A grade is not the plain thing when an AMOUNT is compared: a teaspoon of
    # kosher salt is half the salt a teaspoon of table salt is.
    ("100 g kosher salt", [("Salt", 500, "g")], UNKNOWN),
    ("1 tbsp extra virgin olive oil", [("Olive oil", 500, "ml")], UNKNOWN),
    # Both lots match by name; only the one called what the line says counts.
    ("100 g kosher salt", [("Salt", 500, "g"), ("Kosher salt", 60, "g")], UNKNOWN),
    ("100 g kosher salt", [("Salt", 5, "g"), ("Kosher salt", 600, "g")], ENOUGH),
    # ...for a line that asks for no amount too: the oil that is there is not
    # known to be the neutral one, and the neutral one has run out.
    ("neutral oil, for frying",
     [("Oil", 500, "ml"), ("Neutral oil", 0, "ml")], EMPTY),
    ("neutral oil, for frying",
     [("Oil", 0, "ml"), ("Neutral oil", 500, "ml")], HELD),
]

# --------------------------------------------------------------------------
# No amount asked for: having the food is the requirement. The 62 lines a
# reviewer collected from real recipes, against two pantries — one that stocks
# the plain food ("Salt"), one that stocks exactly what the line names
# ("Kosher salt"). `(line, against the plain pantry, against the exact one)`.
# --------------------------------------------------------------------------
PLAIN_PANTRY = [
    "Salt", "Black pepper", "White pepper", "Olive oil", "Vegetable oil",
    "Oil", "Butter", "Flour", "Parsley", "Basil", "Coriander", "Lemons",
    "Limes", "Icing sugar", "Parmesan", "Sesame seeds", "Chilli flakes",
    "Red pepper flakes", "Hot sauce", "Rice", "Bread", "Sour cream", "Sugar",
    "Honey", "Cinnamon", "Nutmeg", "Thyme", "Bay leaves", "Water",
    "Cooking spray",
]

NO_AMOUNT = [
    ("salt", HELD, HELD),
    ("Salt, to taste", HELD, HELD),
    ("Sea salt, to taste", HELD, HELD),
    ("kosher salt", HELD, HELD),
    ("Kosher salt, to taste", HELD, HELD),
    ("table salt", HELD, HELD),
    ("flaky sea salt", HELD, HELD),
    ("coarse salt", HELD, HELD),
    ("freshly ground black pepper", HELD, HELD),
    ("black pepper, to taste", HELD, HELD),
    ("ground black pepper", HELD, HELD),
    ("cracked black pepper", HELD, HELD),
    ("white pepper, to taste", HELD, HELD),
    # Two foods on one line: not on hand as either, or not judged.
    ("salt and pepper", ABSENT, UNKNOWN),
    ("Salt and pepper, to taste", ABSENT, UNKNOWN),
    ("salt and freshly ground black pepper", UNKNOWN, UNKNOWN),
    ("Salt & pepper", ABSENT, UNKNOWN),
    ("extra virgin olive oil, for frying", HELD, HELD),
    ("extra-virgin olive oil", HELD, HELD),
    ("olive oil, for drizzling", HELD, HELD),
    ("vegetable oil, for frying", HELD, HELD),
    ("oil for frying", HELD, HELD),
    ("Oil, for frying", HELD, HELD),
    # "neutral", "ice", "steamed" and "crusty" are not on the list of grades,
    # so the plain food does not answer for them. A lot of that name does.
    ("neutral oil, for frying", UNKNOWN, HELD),
    ("cooking spray", HELD, HELD),
    ("butter, for greasing", HELD, HELD),
    ("softened butter, for the pan", HELD, HELD),
    ("flour, for dusting", HELD, HELD),
    ("plain flour, for dusting", HELD, HELD),
    # Not on hand BY NAME against the plain pantry — the name rule this module
    # has always had ("all-purpose flour" is plain flour, which is not the
    # lot called "Flour"). Not this table's subject; pinned so it is seen.
    ("all-purpose flour, for dusting", ABSENT, HELD),
    ("fresh parsley, to garnish", HELD, HELD),
    ("chopped parsley, for garnish", HELD, HELD),
    ("fresh basil leaves", ABSENT, HELD),
    ("basil leaves, to serve", ABSENT, HELD),
    ("fresh coriander, to serve", HELD, HELD),
    ("lemon wedges, to serve", ABSENT, HELD),
    ("lime wedges, for serving", ABSENT, HELD),
    ("icing sugar, for dusting", HELD, HELD),
    ("powdered sugar, for dusting", HELD, HELD),
    ("water", HELD, HELD),
    ("cold water", HELD, HELD),
    ("ice water, as needed", UNKNOWN, HELD),
    ("grated parmesan, to serve", HELD, HELD),
    ("Parmesan cheese, for serving", ABSENT, HELD),
    ("sesame seeds, to garnish", HELD, HELD),
    ("red pepper flakes, to taste", HELD, HELD),
    ("chilli flakes", HELD, HELD),
    ("hot sauce, to taste", HELD, HELD),
    ("cooked rice, to serve", HELD, HELD),
    ("steamed rice, for serving", UNKNOWN, HELD),
    ("crusty bread, to serve", UNKNOWN, HELD),
    ("sour cream, to serve", HELD, HELD),
    ("sugar, to taste", HELD, HELD),
    ("honey, to taste", HELD, HELD),
    ("ground cinnamon, for dusting", HELD, HELD),
    ("nutmeg, freshly grated", HELD, HELD),
    ("fresh thyme", HELD, HELD),
    ("bay leaf", ABSENT, HELD),
    ("Salt to taste", HELD, HELD),
    ("Pepper to taste", ABSENT, HELD),
    ("olive oil for frying", HELD, HELD),
    ("parsley for garnish", HELD, HELD),
]

# --------------------------------------------------------------------------
# Rows whose fields and text were stored side by side and do not agree, or
# that have no text at all. `(row, stock, verdict)`; a row is `display` plus
# whatever else the API stored — `quantity`, `unit`, `note`, `qualifier`,
# `free_text`.
# --------------------------------------------------------------------------
ROWS = [
    ({"display": "500 g flour", "quantity": 10, "unit": "g"}, FLOUR, UNKNOWN),
    ({"display": "flour, 500g", "quantity": 10, "unit": "g"}, FLOUR, UNKNOWN),
    ({"display": "1 kg flour", "quantity": 1, "unit": "g"}, FLOUR, UNKNOWN),
    ({"display": "2 dozen eggs", "quantity": 1, "unit": "dozen"},
     [("Eggs", 1, "dozen")], UNKNOWN),
    ({"display": "a dozen eggs", "quantity": 1, "unit": "dozen"},
     [("Eggs", 1, "dozen")], UNKNOWN),
    ({"display": "2 lb potatoes", "quantity": 2, "unit": None},
     [("Potatoes", 2, "count")], UNKNOWN),
    ({"display": "2 eggs", "quantity": 6, "unit": None},
     [("Eggs", 12, "count")], UNKNOWN),
    ({"display": "3 eggs", "quantity": 2, "unit": None},
     [("Eggs", 2, "count")], UNKNOWN),
    ({"display": "12 eggs", "quantity": 1, "unit": None}, EGG, UNKNOWN),
    ({"display": "three eggs", "quantity": 1, "unit": None}, EGG, UNKNOWN),
    ({"display": "eggs (three)", "quantity": 1, "unit": None}, EGG, UNKNOWN),
    ({"display": "one dozen eggs", "quantity": 1, "unit": None}, EGG, UNKNOWN),
    # A unit of the household's own, which `units` has never heard of: it is
    # the row's unit when it stands right behind the number, and it compares
    # with a lot in that very unit and with nothing else.
    ({"display": "2 punnets strawberries", "quantity": 2, "unit": "punnet"},
     [("Strawberries", 3, "punnet")], ENOUGH),
    ({"display": "2 dozen eggs", "quantity": 2, "unit": "dozen"},
     [("Eggs", 2, "dozen")], ENOUGH),
    ({"display": "2 dozen eggs", "quantity": 2, "unit": "dozen"},
     [("Eggs", 1, "dozen")], SHORT),
    ({"display": "2 dozen eggs", "quantity": 2, "unit": "dozen"},
     [("Eggs", 30, "count")], UNKNOWN),
    ({"display": "2 large dozen eggs", "quantity": 2, "unit": "dozen"},
     [("Eggs", 2, "dozen")], UNKNOWN),
    ({"display": "2 dozens of eggs", "quantity": 2, "unit": "dozen"},
     [("Eggs", 2, "dozen")], ENOUGH),
    # a unit and no number is a question about kilograms all the same
    ({"display": "flour", "quantity": 0, "unit": "kg"}, FLOUR, UNKNOWN),
    ({"display": "flour", "quantity": None, "unit": "kg"}, FLOUR, UNKNOWN),
    # the note is part of the line
    ({"display": "eggs", "quantity": 0, "unit": None, "note": "three"},
     EGG, UNKNOWN),
    ({"display": "2 eggs", "quantity": 2, "unit": None, "note": "plus 3 yolks"},
     [("Eggs", 2, "count")], UNKNOWN),
    ({"display": "2 eggs, beaten", "quantity": 2, "unit": None,
      "note": "beaten"}, [("Eggs", 2, "count")], ENOUGH),
    ({"display": "2 eggs", "quantity": 2, "unit": None, "note": "beaten"},
     [("Eggs", 2, "count")], ENOUGH),
    # ...even when its letters happen to stand inside a word of the line
    ({"display": "tenderstem broccoli", "quantity": 0, "unit": None,
      "note": "ten"}, [("Tenderstem broccoli", 1, "count")], UNKNOWN),
    # ...and so is the variety, where the save path puts what it drops from
    # the food box: "twelve eggs", typed there, is the food "eggs" and this
    ({"display": "eggs", "quantity": 0, "unit": None, "qualifier": "twelve"},
     EGG, UNKNOWN),
    ({"display": "2 large eggs", "quantity": 2, "unit": None,
      "qualifier": "large"}, [("Eggs", 2, "count")], ENOUGH),
    # ...and a state either declares is one the line asks for: 150 g of mushrooms
    # is not 100 g of dried ones
    ({"display": "100 g mushrooms", "quantity": 100, "unit": "g",
      "note": "dried"}, [("Mushrooms", 150, "g")], UNKNOWN),
    ({"display": "100 g mushrooms", "quantity": 100, "unit": "g",
      "note": "dried"}, [("Dried mushrooms", 150, "g")], ENOUGH),
    ({"display": "200 g rice", "quantity": 200, "unit": "g",
      "note": "cooked"}, [("Rice", 250, "g")], UNKNOWN),
    ({"display": "200 g rice", "quantity": 200, "unit": "g",
      "qualifier": "cooked"}, [("Rice", 250, "g")], UNKNOWN),
    # a row with no line at all has nothing to be read
    ({"display": "", "quantity": 2, "unit": None, "food": "eggs"},
     [("Eggs", 2, "count")], UNKNOWN),
    ({"display": "", "quantity": 0, "unit": None, "food": "flour"},
     FLOUR, UNKNOWN),
    # prose rows are read like any other
    ({"display": "eggs, three", "quantity": 0, "unit": None,
      "free_text": True}, EGG, UNKNOWN),
    ({"display": "two dozen eggs", "quantity": 0, "unit": None,
      "free_text": True}, EGG, UNKNOWN),
    ({"display": "a good knob of butter, for finishing", "quantity": 0,
      "unit": None, "free_text": True}, BUTTER, UNKNOWN),
    ({"display": "salt, to taste", "quantity": 0, "unit": None,
      "free_text": True}, [("Salt", 5, "g")], HELD),
    # ...and the structured rows that ARE comparable: the text states no
    # amount of its own, so the row is taken at its word.
    ({"display": "flour", "quantity": 200, "unit": "g"},
     [("Flour", 500, "g")], ENOUGH),
    ({"display": "flour", "quantity": 200, "unit": "g"}, FLOUR, SHORT),
    ({"display": "flour, sifted", "quantity": 200, "unit": "g"},
     [("Flour", 500, "g")], ENOUGH),
    ({"display": "eggs", "quantity": 24, "unit": "count"}, EGG, SHORT),
    # a unit row that says "count" is a bare count, as its text is
    ({"display": "2 eggs", "quantity": 2, "unit": "count"},
     [("Eggs", 6, "count")], ENOUGH),
    # a number that is no amount is an amount asked for all the same
    ({"display": "eggs", "quantity": -3, "unit": None}, EGG, UNKNOWN),
    # the editor's own row: the note is already in the line it composed
    ({"display": "1 lb beef, or 450 g", "quantity": 1, "unit": "lb",
      "note": "or 450 g"}, [("Beef", 500, "g")], ENOUGH),
    ({"display": "1/3 lemon", "quantity": 0.33, "unit": None},
     [("Lemon", 1, "count")], ENOUGH),
    # a food the lexicon has never heard of, matched through its food row and
    # vouched for by the lot's own name
    ({"display": "2 dragon fruit", "quantity": 2, "unit": None,
      "food": "dragon fruit"}, [("Dragon fruit", 3, "count")], ENOUGH),
    ({"display": "2 punnets dragon fruit", "quantity": 2, "unit": None,
      "food": "dragon fruit"}, [("Dragon fruit", 3, "count")], UNKNOWN),
]
