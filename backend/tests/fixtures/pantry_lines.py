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
#: Tap water, whatever the lot that matched holds.
ASSUMED = (True, "enough", "assumed")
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
    ("butter 100g", BUTTER, ABSENT),          # no food is called that
    ("2% milk", [("Milk", 2, "count")], UNKNOWN),
    ("1% milk", [("Milk", 1, "count")], UNKNOWN),
    # one, or a thousand
    ("1.000 g flour", FLOUR, UNKNOWN),
    ("1,000 g flour", FLOUR, UNKNOWN),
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
    ("1 lb 4 oz butter", [("Butter", 454, "g")], SHORT),
    ("1 lb 4 oz butter", [("Butter", 570, "g")], ENOUGH),
    ("1 lb 20 oz butter", [("Butter", 9000, "g")], UNKNOWN),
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
    # ...and the brackets that are NOT a second amount
    ("1 cup butter (2 sticks)", [("Butter", 1, "cup")], ENOUGH),
    ("1 cup butter (2 sticks)", [("Butter", 0.5, "cup")], SHORT),
    ("1 lb beef (450 g)", [("Beef", 500, "g")], ENOUGH),
    ("1 lb beef (450 g)", [("Beef", 400, "g")], SHORT),
    ("1 lb beef, or 450 g", [("Beef", 500, "g")], ENOUGH),
    ("1 lb (450 g) beef", [("Beef", 500, "g")], ENOUGH),
    # (the larger of the two counts, and a cup of 237 ml is not 250)
    ("1 cup (250 ml) milk", [("Milk", 250, "ml")], ENOUGH),
    ("1 cup (250 ml) milk", [("Milk", 1, "cup")], ENOUGH),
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
    # spaces round the hyphen: one of half a cup, or one and a half?
    ("1 - 1/2 cups milk", [("Milk", 9, "cup")], UNKNOWN),
    ("2 - 1/2 lb steaks", [("Steaks", 9000, "g")], UNKNOWN),
    ("4 - 1/2 inch thick pork chops", [("Pork chops", 90, "count")], ABSENT),
    ("4-1/2 inch thick pork chops", [("Pork chops", 90, "count")], ABSENT),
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
PACK_SIZES = [
    # the size of the pack is the amount: a can on the shelf may hold half
    ("1 (28 oz) can tomatoes", [("Tomatoes", 1, "can")], UNKNOWN),
    ("1 (14 oz) can tomatoes", [("Tomatoes", 9, "can")], UNKNOWN),
    ("1 can (28 oz) crushed tomatoes", [("Tomatoes", 1, "can")], UNKNOWN),
    ("1 can tomatoes (800 g)", [("Tomatoes", 1, "can")], UNKNOWN),
    ("1 can tomatoes, or 2 kg", [("Tomatoes", 1, "can")], UNKNOWN),
    ("1 can (4 cans) tomatoes", [("Tomatoes", 1, "can")], UNKNOWN),
    ("1 can tomatoes (2 tins)", [("Tomatoes", 1, "can")], UNKNOWN),
    ("2 (400 g) cans tomatoes", [("Tomatoes", 2, "can")], UNKNOWN),
    ("1 stick (113 g) butter", [("Butter", 1, "stick")], UNKNOWN),
    ("1 bunch (100 g) coriander", [("Coriander", 1, "bunch")], UNKNOWN),
    # ...compared with what is measured
    ("1 (28 oz) can tomatoes", [("Tomatoes", 800, "g")], ENOUGH),
    ("1 (28 oz) can tomatoes", [("Tomatoes", 700, "g")], SHORT),
    ("1 can (28 oz) crushed tomatoes", [("Tomatoes", 800, "g")], ENOUGH),
    ("1 can (28 oz) crushed tomatoes", [("Tomatoes", 700, "g")], SHORT),
    ("1 can tomatoes (800 g)", [("Tomatoes", 799, "g")], SHORT),
    ("1 can tomatoes (about 800 g)", [("Tomatoes", 800, "g")], ENOUGH),
    ("1 can tomatoes (heaped 800 g)", [("Tomatoes", 900, "g")], UNKNOWN),
    ("1 can tomatoes, or 2 kg", [("Tomatoes", 2000, "g")], ENOUGH),
    ("1 can tomatoes, or 2 kg", [("Tomatoes", 1999, "g")], SHORT),
    ("1 (400 ml) can coconut milk", [("Coconut milk", 400, "ml")], ENOUGH),
    # ...times the count. Whether two cans are 400 g each or together is not
    # always said, so less than two of them is not called short.
    ("2 (400 g) cans tomatoes", [("Tomatoes", 800, "g")], ENOUGH),
    ("2 (400 g) cans tomatoes", [("Tomatoes", 799, "g")], UNKNOWN),
    ("2 cans tomatoes (800 g)", [("Tomatoes", 1599, "g")], UNKNOWN),
    ("1/2 can (400 g) tomatoes", [("Tomatoes", 399, "g")], UNKNOWN),
    ("1/2 can (400 g) tomatoes", [("Tomatoes", 400, "g")], ENOUGH),
    # two sizes are one if they agree
    ("1 (28 oz) can tomatoes (800 g)", [("Tomatoes", 800, "g")], ENOUGH),
    ("1 (28 oz) can tomatoes (800 g)", [("Tomatoes", 795, "g")], SHORT),
    ("1 (14 oz) can tomatoes (800 g)", [("Tomatoes", 9000, "g")], UNKNOWN),
    ("1 (400 g) can tomatoes, or 400 ml", [("Tomatoes", 9000, "g")], UNKNOWN),
    # "2 x 400g tins" says it outright
    ("2 x 400g tins chopped tomatoes", [("Tomatoes", 800, "g")], ENOUGH),
    ("2 x 400g tins chopped tomatoes", [("Tomatoes", 799, "g")], SHORT),
    ("2 x 400g tins chopped tomatoes", [("Tomatoes", 2, "tin")], UNKNOWN),
    ("1 x 400g tin tomatoes", [("Tomatoes", 1, "tin")], UNKNOWN),
    ("2 × 400 g tomatoes", [("Tomatoes", 799, "g")], SHORT),
    ("2 x 400g jars of tomatoes", [("Tomatoes", 800, "g")], ENOUGH),
    ("2 x 400g tins tomatoes (800 g)", [("Tomatoes", 9000, "g")], UNKNOWN),
    ("2 x 400g tins tomatoes, or 2 kg", [("Tomatoes", 900, "g")], UNKNOWN),
    ("2 x 400-800g tins tomatoes", [("Tomatoes", 900, "g")], UNKNOWN),
    ("2 x 4 eggs", [("Eggs", 2, "count")], UNKNOWN),
    ("2 x 2 cans tomatoes", [("Tomatoes", 2, "can")], UNKNOWN),
    ("2 x 6-pack eggs", [("Eggs", 2, "count")], UNKNOWN),
]

# --------------------------------------------------------------------------
# One amount, written twice. The first is compared; two that are not the same
# amount are none.
# --------------------------------------------------------------------------
TWO_MEASURES = [
    ("200g/7oz butter", [("Butter", 200, "g")], ENOUGH),
    ("200g/7oz butter", [("Butter", 199, "g")], ENOUGH),
    ("200g/7oz butter", [("Butter", 198, "g")], SHORT),
    ("200 g / 7 oz butter", [("Butter", 200, "g")], ENOUGH),
    ("7oz/200g butter", [("Butter", 200, "g")], ENOUGH),
    ("7oz/200g butter", [("Butter", 190, "g")], SHORT),
    ("about 200g/7oz butter", [("Butter", 200, "g")], ENOUGH),
    # further apart than a rounding, the larger of the two counts
    ("50g/2oz butter", [("Butter", 57, "g")], ENOUGH),
    ("50g/2oz butter", [("Butter", 56, "g")], UNKNOWN),
    ("4 oz/125g butter", [("Butter", 125, "g")], ENOUGH),
    # (Enough by the ounces, and not by the grams.)
    ("4 oz/125g butter", [("Butter", 124, "g")], UNKNOWN),
    ("4 oz/125g butter", [("Butter", 114, "g")], UNKNOWN),
    ("4 oz/125g butter", [("Butter", 113.39, "g")], UNKNOWN),        # (tables differ)
    ("4 oz/125g butter", [("Butter", 113, "g")], SHORT),
    ("125g/4 oz butter", [("Butter", 113, "g")], SHORT),
    ("25g/1oz butter", [("Butter", 24, "g")], SHORT),
    ("25 g (1 oz) butter", [("Butter", 29, "g")], ENOUGH),
    ("4 oz (125 g) butter", [("Butter", 124, "g")], UNKNOWN),
    ("4 oz butter, or 125 g", [("Butter", 124, "g")], UNKNOWN),
    ("1 lb (500 g) butter", [("Butter", 454, "g")], UNKNOWN),
    ("1 lb (500 g) butter", [("Butter", 453, "g")], SHORT),
    ("4 oz (125 g) butter, or 4.4 oz", [("Butter", 114, "g")], UNKNOWN),
    ("1 lb (500 g) butter", [("Butter", 500, "g")], ENOUGH),
    ("40g/1½oz butter", [("Butter", 39, "g")], SHORT),
    ("600g/1lb 5oz butter", [("Butter", 600, "g")], ENOUGH),
    ("1lb 5oz/600g butter", [("Butter", 590, "g")], SHORT),
    ("85g/9oz butter", [("Butter", 9000, "g")], UNKNOWN),
    ("200g/70oz butter", [("Butter", 9000, "g")], UNKNOWN),
    ("200g/7oz/2 cups butter", [("Butter", 9000, "g")], UNKNOWN),
    ("200-250g/7-9oz butter", [("Butter", 9000, "g")], UNKNOWN),
    ("200-210g/7oz butter", [("Butter", 9000, "g")], UNKNOWN),
    ("200g/7oz butter, plus 50g/2oz to serve", [("Butter", 9000, "g")],
     UNKNOWN),
    ("200g/7oz butter and 2 eggs", [("Butter", 9000, "g")], ABSENT),
    # a pint is 568 ml or 473
    ("600ml/1 pint milk", [("Milk", 600, "ml")], ENOUGH),
    # (An American pint is 473 ml, and which one is meant nobody says.)
    ("1 pint/600ml milk", [("Milk", 500, "ml")], UNKNOWN),
    ("500ml/1 pint milk", [("Milk", 500, "ml")], ENOUGH),
    ("900ml/1 pint milk", [("Milk", 9000, "ml")], UNKNOWN),
    # a weight beside a cup is what this cook's cup weighs
    ("1 cup (110 g) oats", [("Oats", 100, "g")], SHORT),
    ("1 cup (90 g) oats", [("Oats", 90, "g")], ENOUGH),
    ("1 cup/90g oats", [("Oats", 89, "g")], SHORT),
    ("1 cup (90 g/3 oz) oats", [("Oats", 90, "g")], ENOUGH),
    ("1 cup (90 g/9 oz) oats", [("Oats", 9000, "g")], UNKNOWN),
    ("1 cup oats, or 90 g", [("Oats", 90, "g")], ENOUGH),
    ("3/4 cup (150 g) brown sugar", [("Brown sugar", 150, "g")], ENOUGH),
    ("3/4 cup (150 g) brown sugar", [("Brown sugar", 149, "g")], SHORT),
    ("1 cup (200 g) packed brown sugar", [("Brown sugar", 190, "g")], SHORT),
    ("125 g (1 cup) flour", [("Flour", 237, "ml")], ENOUGH),
    ("125 g (1 cup) flour", [("Flour", 220, "ml")], SHORT),
    # ...and not when no cup of that food weighs that
    ("1 1/2 cups (500 g) flour", [("Flour", 9000, "g")], UNKNOWN),
    ("1 cup (60 g) flour", [("Flour", 9000, "g")], UNKNOWN),
    ("1 cup (120 g) flour (200 g)", [("Flour", 9000, "g")], UNKNOWN),
    ("1 cup (100 g) brown sugar (200 g)", [("Brown sugar", 9000, "g")],
     UNKNOWN),
    # a spoonful of salt is counted as the heaviest there is, whatever it says
    ("1 tsp (3 g) kosher salt", [("Salt", 750, "g")], ENOUGH),
    ("1 tsp (3 g) kosher salt", [("Salt", 4, "g")], UNKNOWN),
    # a pack still has a size, however often it is given
    ("2 x 400g/14oz tins tomatoes", [("Tomatoes", 800, "g")], ENOUGH),
    ("2 x 400g/14oz tins tomatoes", [("Tomatoes", 793, "g")], SHORT),
    ("2 x 400g/4oz tins tomatoes", [("Tomatoes", 9000, "g")], UNKNOWN),
    ("2 (400g/14oz) tins tomatoes", [("Tomatoes", 793, "g")], UNKNOWN),
    ("400g/14oz tin tomatoes", [("Tomatoes", 400, "g")], ENOUGH),
    ("400g/14oz tin tomatoes", [("Tomatoes", 1, "tin")], UNKNOWN),
    ("400g/14oz tins tomatoes", [("Tomatoes", 9000, "g")], UNKNOWN),
    ("1 (28-ounce) can tomatoes", [("Tomatoes", 794, "g")], ENOUGH),
    ("1 (28-ounce) can tomatoes", [("Tomatoes", 780, "g")], SHORT),
    ("1 28-ounce can tomatoes", [("Tomatoes", 780, "g")], SHORT),
    # a weight beside a number of them. Of each, or of both? As much as both.
    ("2 carrots, about 200g, peeled", [("Carrots", 400, "g")], ENOUGH),
    ("2 carrots (200g)", [("Carrots", 300, "g")], UNKNOWN),
    ("1 carrot (100g), peeled", [("Carrots", 99, "g")], SHORT),
    ("1 carrot (100g/3½oz)", [("Carrots", 100, "g")], ENOUGH),
    ("2 carrots (200g)", [("Carrots", 2, "count")], UNKNOWN),
    ("1 lemon (60 ml)", [("Lemons", 90, "ml")], UNKNOWN),
    ("2 carrots (200g each)", [("Carrots", 9000, "g")], UNKNOWN),
    ("2 carrots (plus 200g)", [("Carrots", 9000, "g")], UNKNOWN),
    ("2 carrots, 200g butter", [("Carrots", 9000, "g")], UNKNOWN),
    ("2 carrots (200g), 50g", [("Carrots", 9000, "g")], UNKNOWN),
]

# --------------------------------------------------------------------------
# How much fat is in it. The same food, unless the lot says another figure.
# --------------------------------------------------------------------------
_LEAN = [("Beef mince 5% fat", 600, "g")]
FAT = [
    ("500g beef mince (5% fat)", [("Beef mince", 500, "g")], ENOUGH),
    ("500g beef mince (5% fat)", [("Beef mince", 499, "g")], SHORT),
    ("500g beef mince, 5% fat", [("Beef mince", 500, "g")], ENOUGH),
    ("500g 5% fat beef mince", [("Beef mince", 500, "g")], ENOUGH),
    ("500g beef mince (5% fat)", _LEAN, ENOUGH),
    ("500g beef mince (20% fat)", _LEAN, UNKNOWN),
    ("500g beef mince", _LEAN, UNKNOWN),
    ("500 g 80% lean ground beef", _LEAN, UNKNOWN),
    ("500 g 95% lean ground beef", _LEAN, ENOUGH),
    ("250 ml 2% milk", [("Milk", 250, "ml")], ENOUGH),
    ("250 ml milk (2% fat)", [("Milk 3.5%", 250, "ml")], UNKNOWN),
    ("250 ml milk (2% fat)", [("2% milk", 250, "ml")], ENOUGH),
    ("250 ml milk (2% fat)", [("Skimmed milk", 250, "ml")], UNKNOWN),
    # ...and the "lean" of a figure is not the word on the lot
    ("500 g 80% lean beef mince", [("Lean beef mince", 900, "g")], UNKNOWN),
    ("500 g beef mince (5% fat)", [("95% fat-free beef mince", 500, "g")],
     ENOUGH),
    ("500 g beef mince (5% fat)", [("80% fat-free beef mince", 900, "g")],
     UNKNOWN),
    # fat-free is 0%, however it is written
    ("200 g 5% fat yogurt", [("Fat-free yogurt", 500, "g")], UNKNOWN),
    ("200 g yogurt (5% fat)", [("Yogurt (fat free)", 500, "g")], UNKNOWN),
    ("200 g yogurt, 5% fat", [("Non-fat yogurt", 500, "g")], UNKNOWN),
    ("250 ml milk (3.5% fat)", [("Fat-free milk", 500, "ml")], UNKNOWN),
    ("250 ml milk (3.5% fat)", [("Fat free milk", 500, "ml")], UNKNOWN),
    ("250 ml milk (3.5% fat)", [("Milk (nonfat)", 500, "ml")], UNKNOWN),
    ("200 g yogurt (0% fat)", [("Fat-free yogurt", 200, "g")], ENOUGH),
    ("200 g fat-free yogurt", [("Fat-free yogurt", 200, "g")], ENOUGH),
    ("200 g yogurt", [("Fat-free yogurt", 500, "g")], UNKNOWN),
    # any milk is milk; whole milk is not any
    ("250 ml milk", [("2% milk", 250, "ml")], ENOUGH),
    ("250 ml milk", [("Skimmed milk", 250, "ml")], ENOUGH),
    ("250 ml whole milk", [("2% milk", 500, "ml")], UNKNOWN),
    ("250 ml whole milk", [("Milk 3.5%", 250, "ml")], ENOUGH),
    ("250 ml skimmed milk", [("Milk 3.5%", 500, "ml")], UNKNOWN),
    ("250 ml milk", [("Fat-free milk", 250, "ml")], ENOUGH),
    ("250 ml milk", [("Milk (no fat)", 250, "ml")], ENOUGH),
    ("250 ml milk", [("0% fat milk", 250, "ml")], ENOUGH),
    ("250 ml milk", [("Zero milk", 250, "ml")], UNKNOWN),
    ("250 ml milk (2% fat)", [("Fat-free milk", 500, "ml")], UNKNOWN),
    ("250 ml milk", [("Lactose-free milk", 250, "ml")], UNKNOWN),
    ("250 ml milk", [("Fat-free chocolate milk", 250, "ml")], UNKNOWN),
    ("250 ml whole milk", [("Fat-free milk", 500, "ml")], UNKNOWN),
    ("250 ml semi-skimmed milk", [("Fat-free milk", 500, "ml")], UNKNOWN),
    ("250 ml semi-skimmed milk", [("2% milk", 250, "ml")], ENOUGH),
    ("250 ml semi-skimmed milk", [("Milk 1.5%", 250, "ml")], ENOUGH),
    ("250 ml semi-skimmed milk", [("1% milk", 500, "ml")], UNKNOWN),
    ("250 ml semi-skimmed milk", [("Milk 3.5%", 500, "ml")], UNKNOWN),
    # a figure on the lot that does not say of what is not the line's fat
    ("200 g beef mince (5% fat)", [("20% beef mince", 500, "g")], UNKNOWN),
    ("200 g beef mince (5% fat)", [("5% beef mince", 200, "g")], ENOUGH),
    ("200 g beef mince", [("20% beef mince", 200, "g")], ENOUGH),
    ("200 g cottage cheese (0% fat)", [("4% cottage cheese", 500, "g")], UNKNOWN),
    ("200 ml double cream (48% fat)", [("30% double cream", 500, "ml")], UNKNOWN),
    # no other percentage is fat, and nothing else goes with it
    ("200 g 40% milk chocolate", [("Milk chocolate", 500, "g")], UNKNOWN),
    ("200 g milk chocolate", [("40% milk chocolate", 200, "g")], ENOUGH),
    ("200 g 70% dark chocolate", [("Dark chocolate", 500, "g")], UNKNOWN),
    ("200 g dark chocolate", [("70% dark chocolate", 200, "g")], ENOUGH),
    ("200 g chocolate (70% cocoa)", [("Chocolate", 500, "g")], UNKNOWN),
    ("500g beef mince (5% fat, plus 200g)", [("Beef mince", 9000, "g")],
     UNKNOWN),
    ("500g beef mince (less than 5% fat)", [("Beef mince", 9000, "g")],
     UNKNOWN),
    ("500g beef mince (50%)", [("Beef mince", 9000, "g")], UNKNOWN),
]

# --------------------------------------------------------------------------
# What is done to it. Whole clauses that are known, and no others: anything
# else in one may be another food, or more of this one.
# --------------------------------------------------------------------------
_MUCH = [("Butter", 9000, "g")]
PREPARED = [
    ("200 g butter, melted and slightly cooled", [("Butter", 200, "g")],
     ENOUGH),
    ("200 g butter, melted and slightly cooled", [("Butter", 199, "g")],
     SHORT),
    ("200 ml milk, warmed, plus more as needed", [("Milk", 200, "ml")],
     ENOUGH),
    ("200 g spinach, washed and dried", [("Spinach", 200, "g")], ENOUGH),
    ("200 g spinach, washed and patted dry", [("Spinach", 200, "g")],
     ENOUGH),
    ("200 g prawns, patted dry", [("Prawns", 200, "g")], ENOUGH),
    ("200 g prawns, peeled and deveined, tails left on",
     [("Prawns", 200, "g")], ENOUGH),
    ("200 g rice, rinsed until the water runs clear", [("Rice", 200, "g")],
     ENOUGH),
    ("200 g mushrooms (wiped clean and sliced)", [("Mushrooms", 200, "g")],
     ENOUGH),
    ("200 g chicken breasts, trimmed of excess fat, cut in half",
     [("Chicken breasts", 200, "g")], ENOUGH),
    # a food that is dried is still another one
    ("200 g mushrooms, dried", [("Mushrooms", 200, "g")], UNKNOWN),
    ("200 g mushrooms, washed and dried", [("Dried mushrooms", 200, "g")],
     UNKNOWN),
    # ...and none of it says that the food is fresh, but for these two
    ("200 g dates, stones removed", [("Dates", 200, "g")], ENOUGH),
    ("200 g dates, stones removed", [("Fresh dates", 500, "g")], UNKNOWN),
    ("200 g tuna, warmed", [("Fresh tuna", 500, "g")], UNKNOWN),
    ("20 g thyme, washed and dried", [("Fresh thyme", 20, "g")], ENOUGH),
    ("20 g thyme, washed and dried", [("Dried thyme", 500, "g")], UNKNOWN),
    ("20 g thyme, leaves picked", [("Fresh thyme", 20, "g")], ENOUGH),
    ("20 g fresh thyme, washed and dried", [("Thyme", 500, "g")], UNKNOWN),
    ("20 g fresh apricots, slightly dried", [("Fresh apricots", 20, "g")],
     ENOUGH),
    ("20 g fresh apricots, slightly dried", [("Dried apricots", 500, "g")],
     UNKNOWN),
    ("1 tsp fresh/dried thyme", [("Dried thyme", 500, "g")], ENOUGH),
    # something goes in it
    ("200 g butter, mixed with 2 tbsp cream", _MUCH, UNKNOWN),
    ("200 g butter, mixed with cream", _MUCH, UNKNOWN),
    ("200 g butter, melted with cream", _MUCH, UNKNOWN),
    ("200 g butter, warmed with cream", _MUCH, UNKNOWN),
    ("200 g butter, warmed and cream", _MUCH, UNKNOWN),
    ("200 g butter, trimmed of excess fat and cream", _MUCH, UNKNOWN),
    ("200 g butter, sifted twice with cocoa", _MUCH, UNKNOWN),
    ("200 g butter, beaten with a pinch of salt", _MUCH, UNKNOWN),
    ("200 g butter, plus more cream as needed", _MUCH, UNKNOWN),
    ("200 g butter, plus 50 g more as needed", _MUCH, UNKNOWN),
    # the words of a clause are a food elsewhere
    ("100 g washed and dried mushrooms", [("Mushrooms", 9000, "g")], UNKNOWN),
    ("100 g washed and dried mushrooms", [("Dried mushrooms", 100, "g")],
     ENOUGH),
    ("200 g chicken skins trimmed", [("Chicken", 9000, "g")], ABSENT),
    ("200 g ox tails, trimmed", [("Ox", 9000, "g")], ABSENT),
]

#: A pinch, and "plus extra for": some of it on hand is all they ask for.
SOME_OF_IT = [
    ("a pinch of salt", [("Salt", 1, "g")], HELD),
    ("pinch of salt", [("Salt", 1, "g")], HELD),
    ("Pinch salt", [("Salt", None, "presence")], HELD),
    ("a generous pinch of flaky sea salt", [("Salt", 1, "g")], HELD),
    ("1 pinch salt", [("Salt", 1, "g")], HELD),
    ("2 pinches of salt", [("Salt", 1, "g")], HELD),
    ("a dash of milk", MILK, HELD),
    ("a pinch of salt", [("Salt", 0, "g")], EMPTY),
    ("a pinch of salt", [("Sugar", 5, "g")], ABSENT),
    ("a pinch of salt and pepper",
     [("Salt", 5, "g"), ("Black pepper", 5, "g")], HELD),
    ("50 pinches salt", [("Salt", 1, "g")], UNKNOWN),
    ("a few pinches of salt", [("Salt", 1, "g")], UNKNOWN),
    ("a pinch or two of salt", [("Salt", 1, "g")], UNKNOWN),
    ("a pinch of salt, plus 500 g", [("Salt", 1, "g")], UNKNOWN),
    ("a pinch of salt (three)", [("Salt", 1, "g")], UNKNOWN),
    ("1 pinch (500 g) salt", [("Salt", 1, "g")], SHORT),
    ("1 cup pinch salt", [("Salt", 1, "cup")], UNKNOWN),
    ("200 g flour, plus extra for dusting", [("Flour", 200, "g")], ENOUGH),
    ("200 g flour, plus more for dusting", [("Flour", 200, "g")], ENOUGH),
    ("200 g flour, plus extra for dusting", [("Flour", 199, "g")], SHORT),
    ("3 tbsp butter, melted, plus extra for frying",
     [("Butter", 3, "tbsp")], ENOUGH),
    ("olive oil, plus extra to serve", [("Olive oil", 5, "ml")], HELD),
    ("200 g flour, plus extra", [("Flour", 200, "g")], UNKNOWN),
    ("200 g flour, plus an extra cup for dusting",
     [("Flour", 200, "g")], UNKNOWN),
    ("200 g flour, plus extra for two loaves", [("Flour", 200, "g")], UNKNOWN),
    ("200 g flour, plus 50 g extra for dusting",
     [("Flour", 200, "g")], UNKNOWN),
]

#: Pieces named after the food, and fruit counted through its juice.
PIECES = [
    ("4 garlic cloves", [("Garlic", 4, "clove")], ENOUGH),
    ("4 garlic cloves", [("Garlic", 3, "clove")], SHORT),
    ("4 large garlic cloves, crushed", [("Garlic", 4, "clove")], ENOUGH),
    ("4 cloves garlic", [("Garlic", 3, "clove")], SHORT),
    ("4 garlic cloves", [("Garlic", 4, "count")], UNKNOWN),       # heads
    ("4 garlic cloves", [("Garlic cloves", 4, "count")], ENOUGH),
    ("4 garlic cloves", [("Garlic cloves", 3, "count")], SHORT),
    ("4 garlic cloves (50 g)", [("Garlic", 4, "clove")], UNKNOWN),
    ("4 dozen garlic cloves", [("Garlic", 4, "clove")], ABSENT),
    ("1 celery stick", [("Celery", 1, "stick")], ENOUGH),
    ("2 celery sticks, sliced", [("Celery", 1, "stick")], SHORT),
    ("2 celery sticks", [("Celery", 2, "count")], UNKNOWN),       # heads
    ("1 butter stick", [("Butter", 1, "stick")], ABSENT),        # not listed
    ("juice of 2 lemons", [("Lemons", 2, "count")], ENOUGH),
    ("juice of 2 lemons", [("Lemons", 1, "count")], UNKNOWN),
    ("zest and juice of 1 lemon", [("Lemons", 1, "count")], ENOUGH),
    ("juice of a lemon", [("Lemons", 1, "count")], ENOUGH),
    ("juice of half a lemon", [("Lemons", 1, "count")], UNKNOWN),
    # The rule counts fruit; it does not read any other measure of it.
    ("juice of 1 kg lemons", [("Lemons", 2, "kg")], UNKNOWN),
    ("juice of 1/2 lemon", [("Lemons", 0.4, "count")], UNKNOWN),
    ("juice of 1 lemon (3 tbsp)", [("Lemons", 1, "count")], UNKNOWN),
    ("juice of 1 lemon, plus 2 lemons", [("Lemons", 1, "count")], UNKNOWN),
    ("juice of 1 lemon", [("Lemon juice", 500, "ml")], ABSENT),
    ("juice of 2 dozen lemons", [("Lemons", 2, "count")], UNKNOWN),
]

#: Two foods on a line, from a closed list of pairs.
PAIRS = [
    ("salt and pepper", [("Salt", 5, "g")], ABSENT),
    ("salt and pepper", [("Salt", 5, "g"), ("Black pepper", 5, "g")], HELD),
    ("Kosher salt and white pepper",
     [("Salt", 5, "g"), ("White pepper", 5, "g")], HELD),
    ("pepper and salt", [("Salt", 5, "g"), ("Black pepper", 5, "g")], HELD),
    ("salt and pepper", [("Salt", 0, "g"), ("Black pepper", 5, "g")], EMPTY),
    ("salt and pepper", [("Salt", 5, "g"), ("Black pepper", 0, "g")], EMPTY),
    ("salt and black pepper", [("Black pepper", 5, "g")], EMPTY),
    # a pepper that is counted is the vegetable
    ("salt and pepper", [("Salt", 5, "g"), ("Pepper", 5, "count")], UNKNOWN),
    ("salt and pepper", [("Salt", 5, "g"), ("Pepper", 5, "g")], HELD),
    ("a pinch of pepper", [("Pepper", 5, "count")], UNKNOWN),
    ("salt and pepper", [("Salt and pepper", 5, "g")], HELD),
    ("salt and pepper (500 g)",
     [("Salt", 5, "g"), ("Black pepper", 5, "g")], ABSENT),
    ("1 tsp salt and pepper",
     [("Salt", 50, "g"), ("Black pepper", 50, "g")], ABSENT),
    ("salt and pepper and butter",
     [("Salt", 5, "g"), ("Black pepper", 5, "g"), ("Butter", 5, "g")], UNKNOWN),
    # never split on "and"
    ("butter and flour", [("Butter", 5, "g"), ("Flour", 5, "g")], UNKNOWN),
]

#: Up to two tablespoons of a listed seasoning against grams, at 1.5 g/ml: a
#: teaspoon is 7.4 g and a tablespoon 22.2, whatever the spice.
SPOONFULS = [
    ("2 tbsp curry powder", [("Curry powder", 45, "g")], ENOUGH),
    ("2 tbsp curry powder", [("Curry powder", 44, "g")], UNKNOWN),
    ("1 tsp ground cumin", [("Ground cumin", 8, "g")], ENOUGH),
    ("1 tsp ground cumin", [("Ground cumin", 7, "g")], UNKNOWN),
    ("1 tsp ground cumin", [("Ground cumin", 0, "g")], SHORT),
    ("1 tsp dried thyme", [("Dried thyme", 10, "g")], ENOUGH),
    ("1 tsp dried thyme", [("Thyme", 10, "g")], ENOUGH),
    ("1 tsp dried mint", [("Mint", 10, "g")], UNKNOWN),
    ("1/2 teaspoon kosher salt", [("Salt", 5, "g")], ENOUGH),
    ("1/2 teaspoon kosher salt", [("Salt", 3, "g")], UNKNOWN),
    ("1/2 teaspoon kosher salt", [("Dishwasher salt", 900, "g")], UNKNOWN),
    ("3 tbsp curry powder", [("Curry powder", 900, "g")], UNKNOWN),
    ("30 g curry powder", [("Curry powder", 100, "ml")], UNKNOWN),
    ("1 tsp pepper", [("Pepper", 900, "g")], ENOUGH),
    ("1 tsp pepper", [("Peppers", 900, "g")], UNKNOWN),
    ("1 tsp black pepper", [("White pepper", 900, "g")], ABSENT),
    # ...and of nothing that is not on the list
    ("1 tbsp cocoa powder", [("Cocoa powder", 900, "g")], UNKNOWN),
    ("1 tbsp ground ginger", [("Ginger", 900, "g")], UNKNOWN),
    ("1 tsp ground coriander", [("Coriander", 900, "g")], UNKNOWN),
    ("1 tbsp extra virgin olive oil", [("Olive oil", 500, "ml")], ENOUGH),
    # A packed cup weighs what no list here says it does.
    ("1 cup packed flour", [("Flour", 9, "cup")], UNKNOWN),
    ("100 g packed flour", [("Flour", 900, "g")], UNKNOWN),
]

#: A lot matched by a name that says something else as well.
VARIETIES = [
    ("200 g chocolate", [("Hot chocolate", 500, "g")], UNKNOWN),
    ("250 g milk", [("Malted milk", 500, "g")], UNKNOWN),
    ("200 g water", [("Tonic water", 500, "g")], ASSUMED),
    ("200 g water", [("Water, tonic", 500, "g")], ASSUMED),
    ("200 g water", [("Sea water", 500, "g")], ASSUMED),
    ("200 g salt", [("Fine sea salt", 500, "g")], ENOUGH),
    ("200 g cheddar", [("Vegan cheddar", 500, "g")], UNKNOWN),
    ("200 g cheddar", [("Cheddar (vegan)", 500, "g")], UNKNOWN),
    ("cheddar, to serve", [("Vegan cheddar", 500, "g")], UNKNOWN),
    ("salt, to taste", [("Dishwasher salt", 500, "g")], UNKNOWN),
    ("a pinch of salt", [("Bath salts", 500, "g")], UNKNOWN),
    ("200 g cheddar", [("Mature cheddar", 500, "g")], ENOUGH),
    ("200 g butter", [("Organic butter", 500, "g")], ENOUGH),
    ("200 g vegan cheddar", [("Vegan cheddar", 500, "g")], ENOUGH),
    ("200 g cheddar", [("Vegan cheddar", 500, "g"), ("Cheddar", 200, "g")],
     ENOUGH),
    ("200 g cheddar", [("Vegan cheddar", 500, "g"), ("Cheddar", 150, "g")],
     UNKNOWN),
    ("200 g hot chocolate", [("Chocolate", 500, "g")], UNKNOWN),
    ("250 ml hot milk", [("Milk", 500, "ml")], UNKNOWN),
    # The line's own variety, which its number hid from the name match.
    ("2 spring onions", [("Onions", 8, "count")], UNKNOWN),
    ("2 spring onions", [("Onions", 8, "count"), ("Spring onions", 1, "count")],
     UNKNOWN),
    ("2 spring onions", [("Onions", 8, "count"), ("Spring onions", 2, "count")],
     ENOUGH),
    # A brand is a word nobody here can tell from a variety.
    ("200 g butter", [("Lurpak butter", 500, "g")], UNKNOWN),
    # What only grades it leaves it what it is.
    ("2 eggs", [("Organic free range eggs", 6, "count")], ENOUGH),
    ("1 tbsp olive oil", [("Extra virgin olive oil", 500, "ml")], ENOUGH),
    ("200 g tomatoes", [("Tomatoes, chopped (400 g)", 400, "g")], ENOUGH),
    ("200 g cheddar", [("Mature cheddar", 500, "g")], ENOUGH),
    ("200 g cheddar", [("Cheddar, grated", 500, "g")], ENOUGH),
]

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
    # A pack by either of the two is enough, 454 g or 450, and less is not.
    ("1 lb beef (450 g)", [("Beef", 450, "g")], ENOUGH),
    ("1 lb beef (450 g)", [("Beef", 449, "g")], SHORT),
    ("450 g beef (1 lb)", [("Beef", 450, "g")], ENOUGH),
    ("450 g beef (1 lb)", [("Beef", 449, "g")], SHORT),
    # A name the lexicon does not list is vouched for by a lot of exactly
    # that name — and by nothing less.
    ("100 g kosher salt", [("Kosher salt", 500, "g")], ENOUGH),
    # A grade is not the plain thing when an AMOUNT is compared: a teaspoon of
    # kosher salt is half the salt a teaspoon of table salt is.
    ("100 g kosher salt", [("Salt", 500, "g")], UNKNOWN),
    ("1 tbsp extra virgin olive oil", [("Olive oil", 500, "ml")], ENOUGH),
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
    # Two foods on one line: each is looked for. (Or one lot of the pair.)
    ("salt and pepper", HELD, HELD),
    ("Salt and pepper, to taste", HELD, HELD),
    ("salt and freshly ground black pepper", HELD, HELD),
    ("Salt & pepper", HELD, HELD),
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
    ("all-purpose flour, for dusting", HELD, HELD),
    # A jar of dried parsley is called "Parsley" too.
    ("fresh parsley, to garnish", UNKNOWN, HELD),
    ("chopped parsley, for garnish", HELD, HELD),
    ("fresh basil leaves", UNKNOWN, HELD),
    ("basil leaves, to serve", HELD, HELD),
    ("fresh coriander, to serve", UNKNOWN, HELD),
    ("lemon wedges, to serve", ABSENT, HELD),
    ("lime wedges, for serving", ABSENT, HELD),
    ("icing sugar, for dusting", HELD, HELD),
    ("powdered sugar, for dusting", HELD, HELD),
    ("water", HELD, HELD),
    ("cold water", HELD, HELD),
    ("ice water, as needed", ASSUMED, HELD),
    ("grated parmesan, to serve", HELD, HELD),
    ("Parmesan cheese, for serving", HELD, HELD),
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
    ("fresh thyme", UNKNOWN, HELD),
    ("bay leaf", HELD, HELD),
    ("Salt to taste", HELD, HELD),
    ("Pepper to taste", HELD, HELD),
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
    # "washed and dried" in the note is not "dried"
    ({"display": "200 g mushrooms", "note": "washed and dried"},
     [("Dried mushrooms", 9000, "g")], UNKNOWN),
    ({"display": "200 g spinach", "note": "washed and dried"},
     [("Spinach", 200, "g")], ENOUGH),
    ({"display": "20 g thyme", "note": "washed and dried"},
     [("Fresh thyme", 20, "g")], ENOUGH),
    ({"display": "20 g fresh thyme", "note": "washed and dried"},
     [("Thyme", 500, "g")], UNKNOWN),
    ({"display": "250 ml milk", "note": "3.5% fat"},
     [("Fat-free milk", 500, "ml")], UNKNOWN),
    ({"display": "200 g yogurt", "note": "5% fat"},
     [("Yogurt", 200, "g")], ENOUGH),
    # "200g/7oz" is stored as 200 of nothing, or by a client that read it, of g
    ({"display": "200g/7oz butter", "quantity": 200, "unit": "g"},
     [("Butter", 199, "g")], SHORT),
    ({"display": "200g/7oz butter", "quantity": 200, "unit": "kg"},
     [("Butter", 9000, "g")], UNKNOWN),
    ({"display": "200g/7oz butter", "quantity": 400, "unit": None},
     [("Butter", 9000, "g")], UNKNOWN),
    ({"display": "200g/7oz butter", "quantity": 7, "unit": "oz"},
     [("Butter", 9000, "g")], UNKNOWN),
    # "4 garlic cloves", "2 x 400g tins" and "a pinch" by a client that read
    # the unit, or did not; and a stored amount the line does not state
    ({"display": "4 garlic cloves", "quantity": 4, "unit": "clove"},
     [("Garlic", 3, "clove")], SHORT),
    ({"display": "4 garlic cloves", "quantity": 1, "unit": "clove"},
     [("Garlic", 3, "clove")], UNKNOWN),
    ({"display": "4 garlic cloves", "quantity": 4, "unit": "g"},
     [("Garlic", 9, "g")], UNKNOWN),
    ({"display": "2 x 400g tins tomatoes", "quantity": 2, "unit": "tin"},
     [("Tomatoes", 799, "g")], SHORT),
    ({"display": "2 x 400g tins tomatoes", "quantity": 1, "unit": "tin"},
     [("Tomatoes", 799, "g")], UNKNOWN),
    ({"display": "2 x 400g tins tomatoes", "quantity": 2, "unit": "g"},
     [("Tomatoes", 799, "g")], UNKNOWN),
    ({"display": "1 can tomatoes", "quantity": 1, "unit": "can",
      "note": "28 oz"}, [("Tomatoes", 1, "can")], UNKNOWN),
    ({"display": "a pinch of salt", "quantity": 1, "unit": "pinch"},
     [("Salt", 1, "g")], HELD),
    ({"display": "a pinch of salt", "quantity": 500, "unit": "g"},
     [("Salt", 1, "g")], UNKNOWN),
    ({"display": "a pinch of salt", "quantity": 90, "unit": "pinch"},
     [("Salt", 1, "g")], UNKNOWN),
    ({"display": "a pinch of salt", "quantity": 3, "unit": None},
     [("Salt", 1, "g")], UNKNOWN),
    ({"display": "salt", "quantity": 90, "unit": "pinch"},
     [("Salt", 1, "g")], UNKNOWN),
    ({"display": "juice of 1 lemon", "quantity": 3, "unit": None},
     [("Lemons", 1, "count")], UNKNOWN),
    ({"display": "salt and pepper", "quantity": 0, "unit": None,
      "note": "500 g"}, [("Salt", 5, "g"), ("Black pepper", 5, "g")], ABSENT),
    ({"display": "4 - 1/2 inch thick pork chops", "quantity": 4, "unit": None,
      "food": "pork chops"}, [("Pork chops", 4, "count")], UNKNOWN),
    # the variety may be anywhere on the row
    ({"display": "200 g cheddar", "quantity": 200, "unit": "g",
      "qualifier": "vegan"}, [("Vegan cheddar", 500, "g")], UNKNOWN),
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
