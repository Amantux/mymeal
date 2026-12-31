# Changelog

All notable changes to the **myMeal add-on**. Home Assistant renders this file
in the add-on's Changelog tab, so entries are written for someone deciding
whether to hit Update — not for developers reading a diff.

## 1.2.93

Build-only republish; no user-visible change.

## 1.2.92

- **A background task set to "Same as chat" uses only chat's server and key.** A key
  saved for that task before stays saved, but is not used. If you give the task its own
  provider again, Settings tells you if you need to enter the key again.
- If a background task has its own server and key, open Settings and check that both are
  right. 1.2.90 could connect such a key to chat's server if the task was set to "Same as
  chat" when you updated. To be sure, enter the key again.

## 1.2.91

- **Text with very long gaps no longer slows myMeal down.** A pasted recipe or a
  list line with thousands of spaces in a row could keep it busy for minutes.
  Recipes are read exactly as before.

## 1.2.90

- **🔑 A saved AI key goes only to the server it was entered for.** Change the
  address in Settings, for chat or for background tasks, and myMeal keeps the
  key but doesn't send it to the new address. Settings says so and asks for that
  server's key. Go back to the old address and the key works again.
  - Keys you already saved stay with the address in use when you update.
  - A key set in the add-on options goes only to the address set there. If you
    gave another address in myMeal's Settings, enter the key there too.

## 1.2.89

- **⚖️ Weights now puts the weight first.** "1/2 tsp salt" reads "3 g salt
  (1/2 tsp)". It used to add the weight at the end of the line. A weight the
  recipe states itself is used before one worked out by myMeal.
- **Spices show their weight too**, and so do varieties of a food myMeal already
  knows, like Ceylon cinnamon and dark molasses. Small weights have a decimal.
  A line that names a weight myMeal can't read for certain gets none.
- **AI looks up the weights nobody knows, and shows its source.** With Claude or
  OpenAI as your AI provider, turning on Weights searches the web for each food
  without one: eggs, garlic cloves and kosher salt too. Without them it asks
  Edibl. Searches can cost a little.
- **You approve or reject each find.** It comes with a link to its page.
  Approved, it is your standard weight for that food in every recipe, and the
  link stays beside it. Rejected, it isn't used or suggested again. A food
  without an answer is searched for again after a month, or when you press
  "Search again". Settings, Learned weights lists them all.
  Weights found while importing a recipe now wait for your approval too.

## 1.2.88

Build-only republish; no user-visible change.

## 1.2.87

- **A change made elsewhere right after you open myMeal now shows up.** What the
  assistant, Home Assistant or another device changed in the first 12 seconds
  stayed invisible until something else changed or you loaded the page again.
- Renaming, merging or deleting a food now refreshes the pages that are open
  elsewhere, so a recipe there gets its new allergen and diet answer. An open
  recipe follows changes from elsewhere too, unless you are editing it: then it
  waits until you are done.
- **A search shows only what you searched for.** When the list was being
  refreshed as you typed, all recipes could appear under your search.

## 1.2.86
- **The recipe editor keeps what a line does not say.** When you change a line
  that the editor shows as one text, its stored food stays: "oat milk" behind
  "250 ml whole milk", or gluten free pasta behind "200 g dried pasta". The
  editor used to read the food from the new text alone. It goes only when the
  line names another food, like olive oil instead of butter, and then the page
  tells you.
- **You see it, and one tap takes it out.** Below such a line stands what is
  kept beside it, and why. "What this contains" reads the line and the note,
  but not the stored food or variety. If one of those matters for an allergy,
  write it in the line.
- **"Dairy-free" does not move from milk to cheddar.** When you write another
  food in the line or in its Ingredient box, such a note goes, and "What this
  contains" says milk again. "With peanuts" stays. If the words stand in the
  line itself, as in "250 ml milk (dairy-free)", they stay, and the page asks
  under the line whether they are true of the cheddar.
- What went is named in a message that stays until you close it.
- **"Tidy up with AI" keeps it too.** It sorts what the line says. A food,
  variety or note that the line does not say stays with it.
- "Tidy up with AI" can no longer add "vegan" or "dairy-free" to a line that
  does not say so, or put a food on the wrong line. It tells you what it left
  out, and leaves a line as it was when the AI gave no clear answer for it.

## 1.2.85

- **Settings keeps your AI model and server address when you look at another provider.**
  If you chose another provider under Settings → AI provider and then went back, the
  Model and address boxes were empty, and **Save** deleted what was saved. An API key for your
  own server could then be sent to OpenAI. The boxes now show what is saved for the provider
  you choose. If your AI stopped working after such a Save, enter the model and the address again.
- **If your own server's address was lost that way, replace that server's API key.** myMeal may
  have sent the key to OpenAI in the meantime.
- **Save** stores only what you changed there, so a default model is no longer kept as if you
  had chosen it. **Find Ollama** picks a model that the server has.

## 1.2.84

- **"What can I cook" reads more of the ways recipes write amounts**, so more
  recipes count as something you can make:
  - an amount given twice: "200g/7oz chocolate", "1 cup (90 g/3 oz) oats", "2 x
    400g/14oz tins". If the two are not the same amount, myMeal says that it
    cannot tell;
  - pounds and ounces: "1 lb 2 oz chicken";
  - a weight beside a number: "2 carrots, about 200g";
  - a percentage of fat: "beef mince (5% fat)". If what you have says another
    percentage, or "fat-free", myMeal says that it cannot tell;
  - more words about preparation: "melted and slightly cooled", "washed and
    dried", "tails left on".
- When an amount is given twice, a full pack by either measure is enough: "1 lb
  (450 g)", "8 oz (227 g)". If the two are further apart than a rounding, the
  larger one has to be there: 125 g for "4 oz/125g butter". With only the
  smaller one, myMeal says that it cannot tell.
- When a recipe gives a weight beside a cup, "1 cup (110 g) oats", that weight is
  what counts.

## 1.2.83
- **Changing a recipe through an assistant or Home Assistant no longer loses
  what stood beside a line.** Every ingredient used to be saved again from its
  text alone, also the ones nobody touched. A note like "with peanuts", a linked
  recipe or "oat milk" behind a line that says "milk" was gone, and "What this
  contains" could go from "contains peanuts" to nothing found. Now it is kept,
  and the answer says what was kept and what was removed.
- What was said about one food does not move to another. "Dairy-free" on milk
  goes when the line becomes cheddar; "with peanuts" stays. The answer names both.
- When a line cannot be matched with certainty to the one it replaces, nothing
  is saved, and the answer says what to send instead. Home Assistant's "Update
  recipe" can send that too: write a line as an object, like
  `{"display": "1 cup rice", "note": "with peanuts"}`.
- **If you have changed ingredients that way, please look at those recipes.**
  Each one keeps its last 20 edits under its version history. Restoring the
  version from before the change brings the notes and links back.

## 1.2.82

- **The allergen and diet filter on the Recipes page is much faster after its
  first use.** myMeal remembers what it found for each recipe and checks again
  only what changed: a line, a note, a linked recipe or its own rules. The first
  use after a start still takes a while with many recipes, and the filter then
  says "Checking your recipes…".
- That first check no longer blocks the rest of the app when the page is
  reloaded or open twice.
- With the filter open, a recipe changed in the chat or on another device gets
  its new answer without a reload. That now includes a change to nothing but its
  ingredients.
- If that check fails, the filter you chose stays on. A line above the list says
  that it may be out of date, with "Try again", and recipes that are new or
  changed since say "not checked".

## 1.2.81

- **OpenAI shuts down `gpt-4o-mini` on 14 January 2027, so myMeal now uses `gpt-6-luna`.**
  It costs less per token. OpenAI also shuts down `gpt-4o`, `gpt-4.1` and `gpt-4.1-mini`
  that day. Nothing changes if your base URL is another server, such as LiteLLM or Azure.
  If that server passes requests on to OpenAI, see the documentation.
- **Do you use OpenAI? Look at Settings → AI provider → Model.** myMeal keeps a saved
  model, and the old default was saved with it whenever you saved that form. If the model
  is one of these four, a warning shows below it. Before that date, select
  **Use gpt-6-luna** there, then **Save**.
- When an AI service says it has no such model, myMeal now tells you so, and which setting
  to change. The nutrition task says it too when it could fill in only some recipes.

## 1.2.80

- **"What can I cook" tells fresh from dried.** Dried pasta no longer counts for
  a recipe that wants fresh pasta, nor packet breadcrumbs for fresh ones. When a
  jar just says "Thyme" and the recipe asks for fresh thyme, myMeal says that it
  cannot tell. To settle it, name the item "Fresh thyme" or "Dried thyme" in
  Edibl. For *dried* oregano, thyme, sage, rosemary or marjoram, the plain name
  is enough, unless you keep it as a bunch, a plant or a pot.
- **Tap water stays off your shopping list**, whether it comes from a recipe, a
  meal plan or the assistant. The recipe still shows it, and water you add
  yourself stays. Sparkling, coconut, rose and orange blossom water, and ice,
  are still listed, now under their own names instead of just "water".
- "Ice water" and "ice-cold water" in a recipe count as tap water.
- A line with water and also something to buy, such as "500 ml water to boil 200 g
  pasta", stays on the list whole. So does water with a note such as "for cooking,
  rice".
- "1 bottle of water" is listed as "water", not as "of water".
- "What can I cook" names a missing ingredient in full, also when "vegan" stands
  only in its note or in the food you chose for it, so that the assistant does not
  put plain butter on your list.
- "Water to cook pasta" with "gluten-free" beside it keeps that word on the
  shopping list and in what Edibl is told. "Water, sugar" is no longer listed as
  "sugar water".

## 1.2.79

- **Allergy fix.** "Vegan butter" in a recipe went on the shopping list as
  "butter", "soya milk" as "milk", and both were added up with the ordinary one.
  The list now shortens a food's name only when it knows that every word it
  leaves out is harmless, such as "large", "chopped" or "Greek".
  Any other word stays, also one it has never seen, and the item gets a line of
  its own. It does not matter whether the recipe says it in the line, in
  brackets, as the variety or in the note. The same goes for what Edibl is told.
  Lists you already made are not changed: check them, or build them again.
- You may see a few more lines than before: basmati rice, dried thyme and pork
  sausages are no longer listed as rice, thyme and sausage, and "salt and
  pepper" is no longer listed as pepper alone.
- The Shopping page puts a space between the amount and the food again.

## 1.2.78

- The closed "What this contains" panel names every allergen that was found, and
  also those that may be there: "Contains wheat · May contain milk · Not
  gluten-free".
- A note that another app keeps beside an ingredient, such as "cooked in milk"
  beside "1 cup rice", now counts for allergens and diets.
- So does a note typed in myMeal's own editor, or imported from Tandoor or
  Mealie. "1 cup rice" with the note "milk" was read as rice milk, and "200 g
  butter" with the note "beans" as butter beans; both now say they contain milk.
- A note such as "not gluten-free" or "serve with vegan mayo" no longer turns
  "contains" into "may contain". Only a note that is the claim itself does, such
  as "gluten-free" or "certified vegan".

## 1.2.77

- **Allergy fix: "200 grams flour" is wheat flour.** It was read as "gram flour",
  which is made of chickpeas, so a recipe could show no wheat and no gluten.
  "Gram flour" and "200 g gram flour" are still chickpea flour.
- **Two foods on one line are no longer read as a third.** "Rice, milk" was read as
  rice milk and "butter, beans" as butter beans, both without milk. Such a line now
  says that it was not fully read, and rules nothing out. Put each food on a line of
  its own to get an answer.
- **Fewer ordinary lines are "not fully read".** Notes such as "at room
  temperature", "plus extra to serve" and "drained and rinsed" are now understood.
- You do not have to do anything: every recipe is checked again when you open it.
- A recipe pasted from another program keeps a tab or a wide gap between two words,
  so that two foods in one line are seen as two.
- An ingredient sent by another program as just a food, "rice, milk", was saved as
  rice. The whole line is now kept.

## 1.2.76

- **The Shopping page shows your lists again.** Since October it said "No shopping
  lists" when you opened it, even when there were some. Nothing was lost: what you
  added is still on them. If you pressed "New list" to get them back, you may have
  a few empty lists to delete.

## 1.2.75

- **Allergy fix.** An ingredient written in another alphabet, such as "牛奶" or
  "молоко" (both are milk), was treated as if it had been read and nothing was
  found in it. The recipe could look free of milk and right for every diet. It
  now says that the ingredient was not read, and rules nothing out.
- **The closed "What this contains" panel no longer mixes allergens and diets.**
  A garlic baguette showed "Contains Wheat, Gluten-free". It now shows "Contains
  wheat · Not gluten-free".
- "What this contains" says how many ingredients could not be fully read, and
  names each one, also when only a part of it was not understood.
- More spoons and cups are weighed: most ground spices, tomato paste, oyster and
  Worcestershire sauce, treacle, sultanas and more. A few weights are closer to
  the real thing, such as a cup of icing sugar or a teaspoon of parmesan.
- "What can I cook" does not take a ground spice for the plant, the seeds or the
  jar of sauce, or the other way round: ground cumin and cumin seeds, ground
  mustard and yellow mustard, ground fennel and a fennel bulb.

## 1.2.74

Build-only republish; no user-visible change.

## 1.2.73

Build-only republish; no user-visible change.

## 1.2.72

Build-only republish; no user-visible change.

## 1.2.71

Build-only republish; no user-visible change.

## 1.2.70

Build-only republish; no user-visible change.

## 1.2.69

- Show what a component is made of, and filter the list by allergen (#78).

## 1.2.68

- Link a recipe inside a recipe from the line you already have (#76).

## 1.2.67

Build-only republish; no user-visible change.

## 1.2.66

- Refuse foodcore's weak answers, and split the identity/mass caches (#72).

## 1.2.65

Build-only republish; no user-visible change.

## 1.2.64

Build-only republish; no user-visible change.

## 1.2.63

Build-only republish; no user-visible change.

## 1.2.62

Build-only republish; no user-visible change.

## 1.2.61

Build-only republish; no user-visible change.

## 1.2.60

Build-only republish; no user-visible change.

## 1.2.59

Build-only republish; no user-visible change.

## 1.2.58

- Ship the reference dataset, so conversions work out of the box.

## 1.2.57

- A curated vocabulary for what a cook means by a bare word.

## 1.2.56

- The lexicon was case-sensitive, so title-case foods were unknown.

## 1.2.55

- Compute from reference data, and say which figures are guesses.

## 1.2.54

- Refuse a reference weight for a preparation nobody asked for.

## 1.2.53

- A definition-style row keeps its food name.

## 1.2.52

- A run-in "Tip:" must not terminate the method.

## 1.2.51

Build-only republish; no user-visible change.

## 1.2.50

- Harden the read path and reclaim deleted media files.

## 1.2.49

Build-only republish; no user-visible change.

## 1.2.48

- Address the integration review's two should-fix findings.

## 1.2.47

Build-only republish; no user-visible change.

## 1.2.46

Build-only republish; no user-visible change.

## 1.2.45

- Close the literal-password login backdoor — the missed third sibling.

## 1.2.44

Build-only republish; no user-visible change.

## 1.2.43

Build-only republish; no user-visible change.

## 1.2.42

- Close the last raw-exception leak in extract_json.

## 1.2.41

- Two follow-ups CodeQL surfaced after the rescan.

## 1.2.40

- Resolve 13 open code-scanning alerts (CodeQL + Trivy).

## 1.2.39

Build-only republish; no user-visible change.

## 1.2.38

Build-only republish; no user-visible change.

## 1.2.37

- Medium/Nits sweep — leaks, 500s, wrong results, N+1s, indexes.

## 1.2.36

- FK-safe SQLite rebuild in 0013 downgrade.

## 1.2.35

- Shopping servings, temp clear, unicode parse, search rank, N+1, MCP config.

## 1.2.34

- Deleting a planned recipe or an in-use unit no longer 500s.

## 1.2.33

- Register RATELIMIT_ENABLED in gen_config_docs GROUPS.

## 1.2.32

Build-only republish; no user-visible change.

## 1.2.31

- Scope ingredient foodId/unitId to the group; harden register.

## 1.2.30

- Close the login user-enumeration timing oracle.

## 1.2.29

- Ingress-keyed frame headers, safe_join image path, secret-key perms.

## 1.2.28

- Alias policy hardening — reviewer round.

## 1.2.27

- "Tidy up ingredients" — propose duplicate-food merges.

## 1.2.26

- Carry the qualifier through the editor.

## 1.2.25

- A home for the variety, and for the material boundary.

## 1.2.24

- Rank a name against the household's own foods.

## 1.2.23

Build-only republish; no user-visible change.

## 1.2.22

Build-only republish; no user-visible change.

## 1.2.21

- Background jobs can run on their own SLM server.

## 1.2.20

- Paste schema.org JSON-LD directly, and lint what comes back.

## 1.2.19

- Probe the provider you picked, and say why the model list is empty.

## 1.2.18

- Upgrade to PostgreSQL 18, migrating existing clusters.

## 1.2.17

Build-only republish; no user-visible change.

## 1.2.16

Build-only republish; no user-visible change.

## 1.2.15

Build-only republish; no user-visible change.

## 1.2.14

- A food resolver that splits the variety off the ingredient.

## 1.2.13

- Wire the learned weights into the recipe view, and close three real holes.

## 1.2.12

- Extract oven temperature on import, and parse more ingredient shapes.

## 1.2.11

- How-to videos on recipes, by link or upload.

## 1.2.10

- Close two proven bypasses in the MCP debug surface.

## 1.2.9

- Drop the undeclared *_PROC env var caught by the config contract.

## 1.2.8

Build-only republish; no user-visible change.

## 1.2.7

- Key router-view by path so :id → :id navigation remounts.

## 1.2.6

- Confidence-tiered recipe resolution ranked by tags and description.

## 1.2.5

- Recipe + experiment services, and an integration test harness.

## 1.2.4

Build-only republish; no user-visible change.

## 1.2.3

Build-only republish; no user-visible change.

## 1.2.2

- Run app processes as a non-root user.

## 1.2.1

Build-only republish; no user-visible change.

## 1.2.0 — Stable release

A stability milestone bringing this cycle's work together.

- **Recipes that build on recipes.** Link a sub-recipe as a component (French onion
  soup → a stock/base) and its ingredients now flow everywhere — shopping lists,
  meal-plan shopping, "what can I cook", and nutrition — scaled correctly, shown as
  their own "Made with these recipes" section.
- **Tweak, experiment, keep what works.** Every edit is snapshotted to a restorable
  history, and you can branch an **experiment** to change the method separately, cook
  it, log a rating + feedback, then **promote** the winner or discard it — all from a
  Versions & experiments panel on the recipe.
- **One AI setup across your apps + safer keys.** Copy AI provider settings between
  myMeal / Edibl / HomeHoard (optionally including the key), expose the MCP server
  outside Home Assistant behind per-client keys, and every API key now has a scope
  (Full / REST / MCP) and an access class — **Read-Only or Read-Write**.
- **Report a bug from chat**, and streaming replies are a Settings toggle.

## 1.1.75

- Version-controlled recipes — auto-history + experiments.

## 1.1.74

- Read-Only vs Read-Write API key access class.

## 1.1.73

- Expose MCP outside HA with per-client scoped API keys.

## 1.1.72

- Don't let Alembic disable the app logger.

## 1.1.71

- Optionally include the API key in AI-settings sync (opt-in).

## 1.1.70

- Cross-app AI-settings sync (Settings).

## 1.1.69

- Streaming is a Settings toggle only — remove the per-widget toggle.

## 1.1.68

- Hide the [[REPORT_BUG]] marker while streaming + guard it with a test.

## 1.1.67

- Report-a-bug walkthrough in the assistant.

## 1.1.66

- Pick the background-task model from a selectable dropdown.

## 1.1.65

- Pick a model (SLM) for background tasks from a list.

## 1.1.64

- Separate AI provider/model for background jobs.

## 1.1.63

- Easier Ollama setup — auto-list models, widget setup state, SSRF guard.

## 1.1.62

- Bundle a custom AppArmor profile.

## 1.1.61

- Surface streaming commit failures + drop empty bubble on transport error.

## 1.1.60

Build-only republish; no user-visible change.

## 1.1.59

- Real streaming chat responses (opt-in stream vs POST).

## 1.1.58

- Report-a-bug top-bar action with scrubbed diagnostics.

## 1.1.57

Build-only republish; no user-visible change.

## 1.1.56

Build-only republish; no user-visible change.

## 1.1.55

- Note + model override on myMeal AI-organize; nits (selectinload, docs type).

## 1.1.54

- Expose OPENAI_BASE_URL + AI_TIMEOUT_SECONDS as HA add-on options (Phase 5).

## 1.1.53

- AI organize for myMeal — auto-tag recipes + collections with a review queue.

## 1.1.52

- Async background-job engine for myMeal; bulk nutrition estimation as a job.

## 1.1.51

- Register OLLAMA_SEARCH_KEY in the config-docs generator.

## 1.1.50

Build-only republish; no user-visible change.

## 1.1.49

- Import a recipe by name via Ollama web search.

## 1.1.48

- Add a Database page under Utilities (parity with Edibl/HomeHoard).

## 1.1.47

Build-only republish; no user-visible change.

## 1.1.46

- Assistant can scrape/import recipes from a URL.

## 1.1.45

- Batch count for recipe components steps in 0.5 increments.

## 1.1.44

- Ollama Cloud as a provider option.

## 1.1.43

- Unit/food autocomplete + recipe-component picker in the editor.

## 1.1.42

Build-only republish; no user-visible change.

## 1.1.41

- Structured reorderable step editor + verify ingredient round-trip.

## 1.1.40

- Mealie-style structured ingredient editor + cleaner builder.

## 1.1.39

- UX-review issues on the new/changed screens.

## 1.1.38

- Email a recipe (mailto Markdown) + copy as Markdown.

## 1.1.37

- Address reviewer findings on the feature batch.

## 1.1.36

- Household food preferences honoured by the AI (feature #5).

## 1.1.35

- Cook mode — full-screen guided step-through (feature C).

## 1.1.34

Build-only republish; no user-visible change.

## 1.1.33

- Medications / vitamins module (dose + frequency, per-user).

## 1.1.32

- Clamp/cap recipe-builder inputs (address review).

## 1.1.31

- LLM-powered recipe builder + AI ingredient parsing/matching (Mealie-parity B).

## 1.1.30

- Parse ingredients into structured qty/unit on save (Mealie-parity A).

## 1.1.29

- Serving scaler + weight-based measurement view (features program, phase 1).

## 1.1.28

- Address import/assistant review (best-effort image, caps, tests).

## 1.1.27

- Import images+tags & let the assistant create recipes.

## 1.1.26

- Week view first day box larger — neutralize leaked .card margin.

## 1.1.25

- Meal plan day/week/month toggle + uniform day boxes.

## 1.1.24

Build-only republish; no user-visible change.

## 1.1.23

- Optional Ollama API key (mirror Edibl) for Cloud / secured instances.

## 1.1.22

- Phase 3 config-doc contract + review fixes.

## 1.1.21

- MyMeal find/register client for Shared PostgreSQL (Phase 3).

## 1.1.20

- Address Phase 2 review (credential read-back, silent rotation, isolation).

## 1.1.19

- Shared PostgreSQL add-on with per-app provisioning (Phase 2).

## 1.1.18

- Address Phase 1 review (percent-password crash + partial-boot heal).

## 1.1.17

- Harden auth — concurrency-safe provisioning + spoof-proof ingress peer.

## 1.1.16

- Near-live view sync via a central change-cursor poll.

## 1.1.15

- Live-update views (in-app signal, focus refetch, light poll).

## 1.1.14

Build-only republish; no user-visible change.

## 1.1.13

- **The Home Assistant integration connects reliably.** The add-on now hands the
  companion integration the exact address to reach it (its internal Home
  Assistant hostname) plus a dedicated, revocable API key, so setting up the
  integration "just works" from the auto-discovery prompt instead of failing to
  connect. (The add-on's sidebar was never affected.) Manage or revoke the key
  under **Settings → API keys**.

## 1.1.12

- Rebuild the dashboard into a supportive kitchen hub.

## 1.1.11

- Resilient async states, accessible modals & focus, cohesion.

## 1.1.10

- Harden SQLite for concurrent workers (WAL + busy_timeout + FKs).

## 1.1.9

Build-only republish; no user-visible change.

## 1.1.8

- **Manage API keys from Settings.** Creating, viewing, and revoking API keys
  (for the Home Assistant integration, the MCP server, or a companion app) is
  now in **Settings → API keys** — the obvious place — instead of tucked inside
  the Home Assistant page.
- **Make other people admins.** The first user can now promote other Home
  Assistant users to **admin** (or remove it) under **Settings → Household
  members**. Admins manage settings and keys; everyone else just uses the app.
  There's always at least one admin.
- **Fixed** a rare first-start crash on a brand-new database (a race between
  worker processes creating the tables).

## 1.1.7

- **API keys are now admin-only.** Minting or revoking keys is a household-admin
  action, consistent with the other settings.

## 1.1.6

- **"Find Edibl" is more reliable**, and now tells you *why* when it can't find
  it (e.g. the add-on needs the "manager" role, or you're not running under
  Home Assistant) instead of just failing. It also finds Edibl even when Home
  Assistant won't let add-ons list each other, by trying the usual addresses.

## 1.1.5

- **Everyone gets their own profile.** Behind Home Assistant, each signed-in HA
  user is now a distinct person in myMeal (so chat history is per-person)
  instead of one shared account — while still sharing the same recipes, plan,
  and shopping list. The first user becomes the admin.

## 1.1.4

- **One-paste connect links.** The Home Assistant → API keys panel can now copy a
  **connect link** that bundles myMeal's address + the key, and the Edibl
  connection form accepts an Edibl connect link to fill its URL + token in one
  step — so pairing myMeal and Edibl standalone / across the network is a single
  paste instead of copying two fields. (Behind HA Ingress no key is needed.)

## 1.1.3

Build-only republish; no user-visible change.

## 1.1.2

- **Full undo parity for pantry actions.** Recording that food was eaten/spoiled
  and adding to Edibl's shopping list from myMeal's chat are now **undoable** too
  (previously only adding stock was) — every cross-app pantry change has a
  one-tap Undo, matching myMeal's own actions.

## 1.1.1

- **Undo pantry adds from myMeal's chat.** When myMeal adds stock to Edibl, the
  action chip now has a one-tap **Undo** (routed through a server proxy, since
  the browser can't reach Edibl directly).

## 1.1.0

- **One assistant for the whole kitchen.** When Edibl (the food-inventory app)
  is connected, myMeal's chat can now also **manage your pantry** — check what's
  on hand, add or use up stock, and add to Edibl's shopping list — not just read
  it. It's optional and auto-detected: with no Edibl connected these tools don't
  appear and standalone myMeal is unchanged.
- **More voice/Assist tools.** The MCP server can now **create recipes, plan and
  un-plan meals, and remove shopping items** (not just read), so Home Assistant
  Assist can manage myMeal end to end. Register Edibl's and HomeHoard's MCP
  servers alongside it and one Assist pipeline spans meals, pantry, and household
  inventory.
- **MCP server auth.** New `mcp_server_token` option — set a bearer token Home
  Assistant must present. Blank stays unauthenticated (safe only while the port
  is internal); set it before mapping port 7851 to your LAN.

## 1.0.6

- **Ports are internal-only by default.** myMeal is used via the sidebar
  (Ingress) and Home Assistant reaches the MCP server internally, so nothing is
  published to your network out of the box — the safer default. To allow LAN
  access, assign a host port for `7850` (API) or `7851` (MCP) in the add-on's
  **Network** tab.

## 1.0.5

- **"Find Edibl" now works on Home Assistant Supervised.** The add-on requests
  the Supervisor access it needs, and looks for Edibl on the right port. (If it
  still comes up empty, the URL can be entered manually.)

## 1.0.4

- **Connect Edibl in a couple of clicks.** New **Settings → Edibl** section with
  a **Find Edibl** button (auto-discovers the add-on — no token needed when both
  run behind Home Assistant), a **Test connection** button, and a manual URL for
  standalone setups.

## 1.0.3

- **Set up AI in the app.** Choose your provider (Claude, OpenAI, or Ollama) and
  enter its key/host right in **Settings** — remembered across restarts — instead
  of only via environment variables. Also settable from the add-on options.

## 1.0.2

- **Reuse the Ollama you already run for Home Assistant.** Clearer guidance and a
  helper to point myMeal at the same local Ollama server (no second copy of the
  model in memory).

## 1.0.1

- **Works on phones.** Added a navigation drawer so Settings and every page are
  reachable on mobile (previously the menu was hidden on small screens).

## 1.0.0

Feature milestone (and first stable release).

### Added
- **Companion Edibl integration.** myMeal now works with the Edibl food-inventory
  app: it can pull your real, fresh stock and push planned ingredients for
  reconciliation. Configure `MYMEAL_EDIBL_URL` (and a token).
- **Ambient cooking assistant.** A floating chat button on every page, with
  quick-start suggestions and one-tap **undo** for actions it takes (e.g.
  adding to your shopping list).
- **One typed, validated configuration contract** with a `config_check` command,
  clearer startup diagnostics, and safer secret handling.

### Changed
- **myMeal no longer keeps its own pantry** — inventory is owned by Edibl.
  Inventory-aware features ("what can I cook") use Edibl when connected and are
  otherwise cleanly unavailable. **On upgrade, the old local pantry table is
  removed and its rows are discarded** (that data now lives in Edibl).

## 0.5.x

Pre-1.0 development builds: the initial recipe manager, meal planning, smart
shopping lists, the AI recipe importer and cooking chat, the Home Assistant
add-on / HACS packaging, and brand artwork. See the Git history for details.
