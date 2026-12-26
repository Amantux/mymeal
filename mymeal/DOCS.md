# myMeal — Home Assistant add-on

Recipes, AI meal planning, and smart shopping lists — running inside
Home Assistant, with voice control through Assist.

[![Add repository to My Home Assistant][repo-badge]][repo-link]

## Install

1. Click the button above (or **Settings → Add-ons → Add-on Store → ⋮ →
   Repositories** and paste `https://github.com/Amantux/mymeal`).
2. Find **myMeal** in the store and click **Install**.
3. Click **Start**, then **Open Web UI**.

There is nothing else to configure. The defaults are the intended setup.

## You will not be asked to sign in

The add-on runs behind Home Assistant **ingress**: HA authenticates you before
the request ever reaches myMeal, so a second login would be pure friction. The
add-on therefore ships with `disable_auth: true`, and the web UI asks the
backend directly whether sign-in is required rather than guessing.

**This is safe here and only here.** With `disable_auth` on, every request binds
to a single local user. That is correct behind ingress, where HA is the
gatekeeper. It is *not* safe on a port exposed to your network — see
"Running outside Home Assistant" below.

## Configuration

| Option | Default | What it does |
|---|---|---|
| `disable_auth` | `true` | No login prompt behind ingress. Turn OFF only if you expose port 7850 directly and want myMeal's own login. |
| `allow_registration` | `false` | Whether strangers can create accounts. Irrelevant while `disable_auth` is on. |
| `enable_mcp` | `true` | Runs the MCP server on port 7851 so Assist can use myMeal as a tool. |
| `mcp_server_token` | _(blank)_ | Bearer token Home Assistant must present to the MCP server. Blank is fine while the port stays internal; set it before mapping 7851 to your LAN. |
| `mcp_expose_external` | `false` | Reach the MCP server from **outside** Home Assistant. See "Exposing the MCP server" below — this requires a scoped API key and refuses to start without one. |
| `ai_provider` | _(blank)_ | `claude`, `ollama`, or `openai`. Blank = AI features off; everything else still works. |

### Exposing the MCP server outside Home Assistant

By default the MCP server is only reachable on Home Assistant's internal network
(for the Assist voice integration). To let an external MCP client — e.g. Claude
Desktop or another agent on your LAN — connect, do **all** of the following, in
order:

1. **Mint a scoped key.** In myMeal → Settings → API keys, create a key with scope
   **MCP** (or **Full**). Copy it once (it's shown only at creation). Set its access
   to **Read only** to give a client that can query recipes/plans/inventory but
   cannot modify anything (it's blocked from every mutating MCP tool and, if it's a
   Full key, from POST/PUT/DELETE on the REST API); **Read & write** is the default.
2. **Turn on `mcp_expose_external`** in the add-on Configuration. With it on, every
   MCP request must carry that key as `Authorization: Bearer <key>`, and the server
   **refuses to start** if no MCP/Full key exists — so the endpoint is never open.
3. **Map port 7851** in the add-on's *Network* tab.

Point your client at `http://<home-assistant-host>:7851/sse` with the key as a
bearer token. An MCP-scoped key works **only** at the MCP server — it cannot be
used against the REST API. Revoke a key any time in Settings to cut that client
off. ⚠️ The MCP tools can modify your recipes and meal plans, so treat the key
like a password and prefer putting it behind your own HTTPS reverse proxy when
crossing untrusted networks.

> **One household per MCP server.** The MCP server always operates on one
> household's data: the household its own REST identity belongs to (the
> shared Home Assistant household in the normal setup). A key minted by a
> different household is refused with `401`, and the add-on log says why. Behind
> Home Assistant this is exactly right and nothing to configure.

### What an MCP client can do

**Recipes** — search, read, create, edit and delete them:
`search_recipes`, `get_recipe`, `add_recipe`, `update_recipe`, `delete_recipe`.
`update_recipe` changes only the fields you pass, but supplying `ingredients` or
`steps` replaces that whole list. What an ingredient line held beside its text (a
note, the food it stands for, a linked recipe) is kept, and the assistant is told
what was kept and what went. A claim like "dairy-free" goes when the line names
another food. When myMeal cannot tell which line was meant, it saves nothing and
says what to send instead.

Deleting takes **two steps**: the assistant first gets a preview of what would be
lost (ingredient and step counts, plus how many saved versions go with it) and
has to come back to you before anything is removed. If the name you said matches
more than one recipe — "delete the chicken one" — it lists the matches and
deletes nothing until you pick one.

**Versions & experiments** — every edit is snapshotted automatically, and you can
branch an experiment to try a variation without touching the live recipe:
`list_recipe_versions`, `start_recipe_experiment`, `update_experiment`,
`add_experiment_feedback`, `promote_experiment`, `restore_recipe_version`,
`discard_experiment`. Promote and restore are reversible — the previous state is
snapshotted first, so you can always roll back. `discard_experiment` deletes a
version for good, so like `delete_recipe` it previews and waits for your yes.

**Planning, shopping and cooking** — `whats_for_dinner`, `what_can_i_cook`,
`plan_week`, `plan_meal`, `remove_planned_meal`, `get_shopping_list`,
`add_to_shopping_list`, `remove_from_shopping_list`, `list_inventory`,
`start_cooking`, `next_step`.

A **Read only** key may only call the query tools (`search_recipes`,
`get_recipe`, `list_recipe_versions`, `whats_for_dinner`, `what_can_i_cook`,
`get_shopping_list`, `list_inventory`, `start_cooking`, `next_step`); every other
tool is refused.

### Turning on the AI features

myMeal works fully without AI — you just lose recipe-import-from-URL,
"what can I cook", plan generation, and the chat assistant.

Configuration is by environment / add-on options (the Settings page shows
provider status but does not edit it):

- **`ollama`** — fully local, no API key, nothing leaves your network. This is
  the privacy-preserving choice.

  **Already running Ollama for Home Assistant's conversation agent? Reuse it —
  it's the same server.** Home Assistant's Ollama integration connects *out* to
  an Ollama server and does not re-share that model with other apps, so myMeal
  cannot route *through* Home Assistant — but it can talk to the very same
  Ollama directly. One server, both consumers, no duplicate model in memory.

  Point myMeal at it:

  ```
  MYMEAL_AI_PROVIDER=ollama
  MYMEAL_OLLAMA_HOST=http://<your-ollama-host>:11434
  ```

  Use the same host you gave the HA Ollama integration — often the Ollama
  add-on's hostname (e.g. `http://local-ollama:11434`), `http://homeassistant.local:11434`,
  or the Docker host. If myMeal can't reach it, Ollama is probably bound to
  loopback only; start it with `OLLAMA_HOST=0.0.0.0` so other containers can
  connect.

  (There is also a helper endpoint, `GET /api/v1/ai/discover-ollama`, that probes
  those addresses and reports what it finds — handy for confirming the host to
  put in `MYMEAL_OLLAMA_HOST`.)
- **`claude`** / **`openai`** — better quality, but recipe text and your
  question are sent to that provider. Requires an API key (`MYMEAL_ANTHROPIC_API_KEY`
  / `MYMEAL_OPENAI_API_KEY`) and costs money per request. OpenAI uses `gpt-6-luna`
  unless you choose another model; another server at `MYMEAL_OPENAI_BASE_URL` is asked for
  `gpt-4o-mini`, as before. OpenAI shuts `gpt-4o-mini`, `gpt-4o`, `gpt-4.1` and
  `gpt-4.1-mini` down on 14 January 2027.

  **Does your own gateway pass requests on to OpenAI?** myMeal cannot see that, so it shows no
  warning. A blank model or a saved `gpt-4o-mini` stops working there on 14 January 2027 too.
  Before that date, set the model to one that your gateway offers. If you choose `gpt-6-luna`,
  chat may be refused unless the gateway adds `reasoning_effort: none`, because chat uses
  tools. That last point comes from OpenAI's documentation; we have not tried it.

Recipe import tries the page's embedded structured data **first** and only falls
back to the AI when a site doesn't publish any — so most imports cost nothing
even with a paid provider configured.

**Local model server** (LM Studio, vLLM, llama.cpp): use `MYMEAL_AI_PROVIDER=openai`
and set `openai_base_url` (add-on option) to its OpenAI-compatible endpoint.

Unlike the other apps, myMeal's provider is set in the **Settings** page (or add-on
options), and each household remembers its own choice.

### AI organize (Settings page)

Once a provider is on, two background jobs help tidy your collection:

- **Nutrition** — estimate per-serving nutrition for every recipe that lacks it.
- **AI organize** — **Auto-tag recipes** (confident tags matching an existing tag
  apply automatically; the rest wait for review) and **Propose collections** (named
  groupings like "Weeknight dinners"). Review pending suggestions on the **Review**
  page (accept/reject); your choices train later runs. Add a *note* or override the
  *model* per run if you like.

## Connect Edibl (food inventory)

If you also run the companion **Edibl** app, connecting it powers
inventory-aware cooking — "what can I cook right now?" from your real, fresh
stock.

**Easiest path (both as Home Assistant add-ons):** open myMeal → **Settings →
Edibl** → **Find Edibl**. myMeal asks the Supervisor for the Edibl add-on and
fills in its address. Because both run behind ingress, **no token is needed** —
click **Save** and you're connected. **Test connection** confirms it.

Running Edibl standalone (with its own login)? Enter its URL and paste an Edibl
API token (Edibl → its tokens screen). The token is stored on this server only
and never shown again.

**One chat, both apps.** Once Edibl is connected, myMeal's chat can also *manage*
your pantry — "do we have eggs?", "add 2 L milk to the pantry", "we ate the
leftovers" — not just read it. Every pantry change it makes shows a one-tap
**Undo**, just like myMeal's own actions. And Edibl's chat gains myMeal tools too (look up
recipes, plan meals, manage its shopping list). It's fully optional: if the other
app isn't connected, neither chat shows the other's tools, and each app is
completely standalone.

## Voice control with Assist

The add-on runs an MCP server on port `7851`. To let Assist cook with it:
**Settings → Devices & Services → Add Integration → Model Context Protocol**,
then point it at the SSE endpoint.

By default the port is **internal only** — Home Assistant reaches it over its
own network, so use the add-on's hostname:

```
http://<mymeal-addon-hostname>:7851/sse
```

You shouldn't have to work that hostname out. While the add-on is running it
publishes the exact SSE URL (and the MCP port, plus `mcp_server_token` when you've
set one) to Home Assistant over Supervisor discovery, alongside the details the
companion integration already uses — so the address is available rather than
guessed. Nothing is published when `enable_mcp` is off.

Prefer a fixed address, or connecting from another machine? Open the add-on's
**Network** tab, give port `7851` a host port, and use
`http://<your-ha-host>:7851/sse` instead. If you map the port to the LAN, set
`mcp_server_token` first and give Assist the same token.

Ask things like *"what's for dinner?"*, *"add milk to my shopping list"*,
*"plan carbonara for Friday"*, or *"what can I cook with what I have?"*.

**One assistant across every app.** Add an MCP Client entry for each app you run —
myMeal (`:7851`), Edibl (`:7767`), HomeHoard (`:7766`) — and point a single Assist
pipeline at them. One voice/chat agent then spans meals, pantry, and household
inventory: *"what's expiring, what can I cook, and where's the drill?"*

For entities (sensors, a meal-plan calendar, services), also install the
companion **myMeal integration** from HACS — see the repository README. The
integration auto-discovers this add-on, so you should not need to type a URL.

## Network & ports

Out of the box myMeal is **fully internal**: the web UI is reached through the
Home Assistant sidebar (ingress), and the MCP server is reached by Home
Assistant over its internal network. **No ports are published to your network**,
which is the recommended, most secure setup.

If you want direct LAN access, open the add-on's **Network** tab and assign a
host port:

| Port | Give it a host port when you want to… |
|---|---|
| `7850` | reach the REST API directly from the LAN, let the HACS integration connect over the network instead of the internal one, or subscribe to the meal-plan calendar feed (see below) |
| `7851` | reach the MCP server from a machine other than Home Assistant |

Leave a port blank to keep it internal-only. You can change the host port here
at any time.

## Subscribe to your meal plan in a calendar

The **Meal plan** page has a *Subscribe in your calendar* card. Publish a link
there and your meal plan appears as all-day events in any calendar app — Apple
Calendar, Google Calendar, Thunderbird — or in Home Assistant itself via the
**Remote Calendar** integration. It is a live subscription, so edits to the plan
show up on the next sync rather than needing a re-import.

Two things to know before you publish:

- **You must give port `7850` a host port first** (see the table above).
  Calendar apps cannot sign in to Home Assistant, so they cannot use the
  sidebar (ingress) address — they need to reach myMeal directly. The card
  tells you the address to use once the port is mapped.
- **The link is the password.** It needs no sign-in, so anyone who has it can
  read your meal plan — that is what makes it work in a calendar app. Nothing
  else is exposed: no recipes, no shopping lists, no account details, and
  nothing can be changed through it.

Use **Replace link** if you think a link has been shared too widely; the old one
stops working immediately and every calendar subscribed to it stops updating
until you hand out the new one. **Stop sharing** withdraws the feed entirely.

The feed carries the last four weeks plus everything you have planned ahead.

## Better gram weights (optional USDA reference data)

myMeal converts "1 cup flour" to grams so it can scale a recipe and build a
shopping list. Out of the box it uses a built-in table of about 41 everyday
densities — enough for flour, sugar, oil and milk, and silent for everything
else.

You can give it the USDA FoodData Central portion weights instead, which cover
thousands of foods and say where each number came from. **This is optional and
off until you do it**; nothing changes on upgrade, and nothing is downloaded for
you — the USDA export is several gigabytes, so pulling it in the background
would be a surprise on a NUC with an SD card.

Build it once, from a machine with the export (not necessarily this one):

```bash
# 1. Download "Full Download of All Data Types" (CSV) from
#    https://fdc.nal.usda.gov/download-datasets.html and unzip it.
# 2. Build the compact dataset file (tens of MB, not gigabytes):
python3 -m foodcore.cli build-usda \
    --fdc-dir ./FoodData_Central_csv \
    --out ./foodcore.sqlite \
    --dataset-version "April 2025" --retrieved 2025-04-01
# 3. Check what it wrote:
python3 -m foodcore.cli info --dataset ./foodcore.sqlite
```

For a much smaller file covering the best-measured foods only, add
`--data-type foundation_food` (or `--data-type sr_legacy_food`) to the build.

Copy `foodcore.sqlite` into the add-on's data directory (for example via the
`share` folder, which is mapped into the add-on), then set:

```yaml
foodcore_dataset: /data/foodcore.sqlite
```

and restart. Keep it under `/data` so Home Assistant backs it up with your
recipes.

What to expect:

- Where USDA has a measured weight for the food and the measure, that weight is
  used — it beats the built-in density, because it was measured rather than
  remembered.
- Where it does not, or where the match is uncertain, myMeal falls back to the
  built-in table exactly as before. **You never get a worse answer than you
  have today, only more of them.**
- Where neither knows, the line is left as written rather than converted to a
  made-up number. "1 cup onions" is the honest example: USDA publishes 160 g for
  a cup chopped and 115 g sliced, and myMeal will not pick one for you.
- A preparation is only used if you asked for it. "1 cup dried onions" may use
  the dried weight; "1 cup onions" will never be answered with it, because a cup
  of dried onion weighs about a third of a cup of raw.
- A path that does not exist is logged as a warning and ignored; the add-on
  starts normally. `enable_foodcore: false` ignores an imported dataset without
  deleting it.

## Data and backups

Everything lives in the add-on's data directory: a SQLite database plus uploaded
recipe images. It is included in normal **Home Assistant backups** — take one
before upgrading if your collection matters to you.

Nothing is sent anywhere unless you explicitly configure a cloud AI provider.

## Running outside Home Assistant

The same image runs standalone via `docker compose` (see the repository README).
In that mode **auth stays on**: `MYMEAL_DISABLE_AUTH` defaults to `false`, and
you should set a strong `MYMEAL_SECRET_KEY`. Never set `MYMEAL_DISABLE_AUTH=true`
on anything reachable from an untrusted network.

## Troubleshooting

**"Open Web UI" shows a login screen.**
That should not happen behind ingress. Check that `disable_auth` is still `true`
in the add-on configuration, then restart the add-on.

**The add-on won't start.**
Check **Log** in the add-on page. The most common cause is port `7851` already
being in use by another add-on; set `enable_mcp: false` to free it.

**AI features return an error.**
Confirm `ai_provider` matches the credentials you configured (env / add-on
options). For Ollama, confirm the add-on can reach your Ollama host — it is a
separate service
and is not bundled here.

**Assist can't see myMeal.**
Confirm `enable_mcp: true`, the add-on is running, and the MCP integration URL
uses your HA host's real address (not `localhost`, which resolves inside the
container, not on your network).

## Support

Issues and questions: <https://github.com/Amantux/mymeal/issues>

[repo-badge]: https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg
[repo-link]: https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FAmantux%2Fmymeal
