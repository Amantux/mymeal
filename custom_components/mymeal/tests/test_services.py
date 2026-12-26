"""Home Assistant service behaviour for recipe CRUD + versions/experiments.

These drive REAL `hass.services.async_call`s through the REAL coordinator with
only the HTTP layer mocked, so a regression in either the service schemas or the
coordinator's body-building fails a test. The two that matter most:

  * `update_recipe` must send ONLY the fields the caller supplied — the API
    replaces ingredients/steps whenever those keys are present, so a partial
    edit that leaked a default would silently wipe a stored list.
  * `delete_recipe` must refuse without an explicit confirmation, and must
    refuse an ambiguous name even WITH one. Deletes are irreversible; edits are
    recoverable from the auto-snapshot history.
"""
import os

import pytest
import voluptuous as vol
import yaml
from homeassistant.helpers import aiohttp_client
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mymeal import services
from custom_components.mymeal.const import (
    CONF_HOST,
    CONF_PORT,
    CONF_TOKEN,
    DOMAIN,
)
from custom_components.mymeal.coordinator import MyMealDataUpdateCoordinator

BASE = "http://127.0.0.1:7850"
RECIPES = f"{BASE}/api/v1/recipes"
# One endpoint answers "which recipe did they mean?" for every caller.
RESOLVE = f"{RECIPES}/resolve"
SERVICES_YAML = os.path.join(os.path.dirname(__file__), "..", "services.yaml")

RECIPE = {"id": "r1", "name": "Soup", "servings": 4,
          "ingredients": [{"display": "2 onions"}], "steps": [{"text": "Chop"}]}


async def _setup(hass):
    """Register the services against a real coordinator (HTTP is mocked)."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "http://127.0.0.1", CONF_PORT: 7850, CONF_TOKEN: ""},
    )
    entry.add_to_hass(hass)
    session = aiohttp_client.async_get_clientsession(hass)
    coordinator = MyMealDataUpdateCoordinator(hass, session, entry)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await services.async_register(hass)
    return coordinator


def _bodies(aioclient_mock, method):
    """Request bodies sent with `method` ("put"/"post"/"delete")."""
    return [c[2] for c in aioclient_mock.mock_calls if c[0].lower() == method]


# --- registration ---------------------------------------------------------

async def test_every_documented_service_is_registered(hass):
    """services.yaml and the registrations must match 1:1 in both directions.

    An entry with no registration is a service the UI offers but that does
    nothing; a registration with no entry is invisible in Developer Tools.
    """
    await _setup(hass)
    with open(SERVICES_YAML) as fh:
        documented = set(yaml.safe_load(fh))
    registered = set(hass.services.async_services().get(DOMAIN, {}))

    assert documented - registered == set(), "documented but not registered"
    assert registered - documented == set(), "registered but not documented"
    # Guard against the set silently shrinking to nothing.
    assert "delete_recipe" in registered and "update_recipe" in registered


# --- update_recipe must not clobber --------------------------------------

async def test_update_recipe_omits_fields_the_caller_did_not_supply(
    hass, aioclient_mock
):
    """A name-only edit must not carry ingredients/steps into the PUT body."""
    aioclient_mock.get(RESOLVE, json={"confidence": "high", "recipe": RECIPE})
    aioclient_mock.put(f"{RECIPES}/r1", json={"id": "r1", "name": "Better Soup"})
    await _setup(hass)

    await hass.services.async_call(
        DOMAIN, "update_recipe",
        {"name_or_id": "r1", "name": "Better Soup"},
        blocking=True, return_response=True,
    )

    body = _bodies(aioclient_mock, "put")[0]
    assert body == {"name": "Better Soup"}
    assert "ingredients" not in body   # the whole point: no silent wipe
    assert "steps" not in body


async def test_update_recipe_with_an_explicit_empty_list_still_clears(
    hass, aioclient_mock
):
    """Passing [] deliberately IS a clear — only omission must be a no-op."""
    aioclient_mock.get(RESOLVE, json={"confidence": "high", "recipe": RECIPE})
    aioclient_mock.put(f"{RECIPES}/r1", json={"id": "r1", "name": "Soup"})
    await _setup(hass)

    await hass.services.async_call(
        DOMAIN, "update_recipe",
        {"name_or_id": "r1", "ingredients": []},
        blocking=True, return_response=True,
    )

    assert _bodies(aioclient_mock, "put")[0] == {"ingredients": []}


async def test_update_recipe_says_what_was_kept_beside_the_lines(hass, aioclient_mock):
    """The API keeps what a bare line does not mention: this sends the lines
    alone, and hands on what the API says it kept and removed."""
    aioclient_mock.get(RESOLVE, json={"confidence": "high", "recipe": RECIPE})
    aioclient_mock.put(f"{RECIPES}/r1", json={"id": "r1", "name": "Soup", "ingredientChanges": {
        "kept": ["note 'with peanuts' on '1 cup rice'"], "removed": []}})
    await _setup(hass)

    result = await hass.services.async_call(
        DOMAIN, "update_recipe",
        {"name_or_id": "r1", "ingredients": ["1 cup rice"]},
        blocking=True, return_response=True,
    )

    assert _bodies(aioclient_mock, "put")[0] == {"ingredients": [{"display": "1 cup rice"}]}
    assert result["status"] == "ok"
    assert result["kept"] == ["note 'with peanuts' on '1 cup rice'"]
    assert "removed" not in result


async def test_a_line_can_say_what_stands_beside_it(hass, aioclient_mock):
    """The only way from here to remove a note, or to answer when myMeal asks
    which line was meant. It asks in these very names."""
    aioclient_mock.get(RESOLVE, json={"confidence": "high", "recipe": RECIPE})
    aioclient_mock.put(f"{RECIPES}/r1", json={"id": "r1", "name": "Soup"})
    await _setup(hass)
    rows = [{"display": "5 cups rice", "note": "", "qualifier": "", "food": "rice",
             "refRecipeId": "", "section": "Top"}, "1 tsp salt"]

    await hass.services.async_call(
        DOMAIN, "update_recipe", {"name_or_id": "r1", "ingredients": rows},
        blocking=True, return_response=True,
    )
    assert _bodies(aioclient_mock, "put")[0] == {
        "ingredients": [rows[0], {"display": "1 tsp salt"}]}

    for wrong in ({"display": "5 cups rice", "variety": ""}, {"note": "no line"}):
        with pytest.raises(vol.Invalid):
            await hass.services.async_call(
                DOMAIN, "update_recipe", {"name_or_id": "r1", "ingredients": [wrong]},
                blocking=True, return_response=True,
            )
    assert len(_bodies(aioclient_mock, "put")) == 1


async def test_update_recipe_hands_on_why_nothing_was_saved(hass, aioclient_mock):
    aioclient_mock.get(RESOLVE, json={"confidence": "high", "recipe": RECIPE})
    aioclient_mock.put(f"{RECIPES}/r1", status=422, json={
        "error": "Nothing was saved: it is not clear."})
    await _setup(hass)

    result = await hass.services.async_call(
        DOMAIN, "update_recipe",
        {"name_or_id": "r1", "ingredients": ["5 cups rice"]},
        blocking=True, return_response=True,
    )

    assert result == {"status": "error", "error": "Nothing was saved: it is not clear."}


# --- delete_recipe requires confirmation ---------------------------------

async def test_delete_recipe_without_confirm_deletes_nothing(hass, aioclient_mock):
    aioclient_mock.get(RESOLVE, json={"confidence": "high", "recipe": RECIPE})
    aioclient_mock.get(f"{RECIPES}/r1/versions", json={"items": [{"id": "v1"}]})
    await _setup(hass)

    result = await hass.services.async_call(
        DOMAIN, "delete_recipe",
        {"name_or_id": "r1", "confirm": False},
        blocking=True, return_response=True,
    )

    assert result["status"] == "confirm_required"
    assert result["name"] == "Soup"          # names what would be lost
    assert result["versions"] == 1           # and how many versions go with it
    assert not _bodies(aioclient_mock, "delete")


async def test_delete_recipe_with_confirm_deletes(hass, aioclient_mock):
    aioclient_mock.get(RESOLVE, json={"confidence": "high", "recipe": RECIPE})
    aioclient_mock.delete(f"{RECIPES}/r1", json={})
    await _setup(hass)

    result = await hass.services.async_call(
        DOMAIN, "delete_recipe",
        {"name_or_id": "r1", "confirm": True},
        blocking=True, return_response=True,
    )

    assert result["status"] == "ok"
    assert result["deleted"] == "Soup"
    assert len(_bodies(aioclient_mock, "delete")) == 1


async def test_delete_recipe_refuses_an_ambiguous_name_even_when_confirmed(
    hass, aioclient_mock
):
    """Confirmation is not a licence to guess which recipe was meant."""
    aioclient_mock.get(
        RESOLVE,
        json={
            "confidence": "low",
            "candidates": [
                {"id": "r1", "name": "Chicken Soup", "tags": ["soup"],
                 "description": "warming", "matchedOn": "name"},
                {"id": "r2", "name": "Chicken Pie", "tags": ["pie"],
                 "description": "", "matchedOn": "name"},
            ],
        },
    )
    await _setup(hass)

    result = await hass.services.async_call(
        DOMAIN, "delete_recipe",
        {"name_or_id": "chicken", "confirm": True},
        blocking=True, return_response=True,
    )

    assert result["status"] == "needs_clarification"
    assert len(result["candidates"]) == 2
    assert not _bodies(aioclient_mock, "delete")


async def test_a_low_confidence_read_returns_ranked_candidates_not_a_guess(
    hass, aioclient_mock
):
    """The clarification must carry enough for a user to choose: tags and text.

    A bare list of names is not actionable when the names are the ambiguous part
    ("Chicken Soup" vs "Chicken Pie"); the tags are what distinguish them.
    """
    aioclient_mock.get(
        RESOLVE,
        json={
            "confidence": "low",
            "candidates": [
                {"id": "r1", "name": "Chicken Soup", "tags": ["soup", "light"],
                 "description": "warming", "matchedOn": "name"},
                {"id": "r2", "name": "Butter Chicken", "tags": ["curry"],
                 "description": "rich", "matchedOn": "tag"},
            ],
        },
    )
    await _setup(hass)

    result = await hass.services.async_call(
        DOMAIN, "get_recipe", {"name_or_id": "chicken"},
        blocking=True, return_response=True,
    )

    assert result["status"] == "needs_clarification"
    first = result["candidates"][0]
    assert first["tags"] == ["soup", "light"]
    assert first["description"] == "warming"
    assert first["matchedOn"] == "name"
    # Nothing was read as if it were the answer.
    assert "ingredients" not in result


# --- response shape -------------------------------------------------------

async def test_list_recipe_versions_returns_the_documented_shape(
    hass, aioclient_mock
):
    aioclient_mock.get(RESOLVE, json={"confidence": "high", "recipe": RECIPE})
    aioclient_mock.get(
        f"{RECIPES}/r1/versions",
        json={"items": [
            {"id": "v1", "kind": "auto", "status": "open", "label": "Edit",
             "rating": None},
            {"id": "v2", "kind": "experiment", "status": "open",
             "label": "More thyme", "rating": 4},
        ]},
    )
    await _setup(hass)

    result = await hass.services.async_call(
        DOMAIN, "list_recipe_versions", {"name_or_id": "r1"},
        blocking=True, return_response=True,
    )

    assert result["status"] == "ok"
    assert result["recipe"] == "Soup"
    assert [v["id"] for v in result["versions"]] == ["v1", "v2"]
    assert result["versions"][1]["kind"] == "experiment"
    assert result["versions"][1]["rating"] == 4


# --- what can I cook: the sentence must not outrun the facts ----------------

def _spoken(**top):
    suggestion = {"name": "Pancakes", "haveCount": 3, "totalCount": 3, **top}
    return services.speak_suggestions({"status": "ok", "suggestions": [suggestion]})


def test_speech_says_you_can_only_when_the_amounts_were_checked():
    assert _spoken(canMake=True) == "You can make Pancakes with what you have."


def test_speech_does_not_call_a_short_or_unchecked_recipe_makeable():
    """3 of 3 on hand is presence. Short of one and unable to check another is
    not 'you can make this', and voice is where nobody sees the detail."""
    said = _spoken(canMake=False, shortCount=1, missingCount=0, unknownCount=1)

    assert said == ("You could make Pancakes — you have 3 of 3 ingredients. "
                    "There isn't enough of 1 of them. "
                    "I couldn't check the amount of 1.")


def test_speech_does_not_count_tap_water_as_missing():
    """It is not on hand, and it is not wanted: 2 of 4 on hand and one of the
    four is water, one is not there, one is short."""
    said = _spoken(
        haveCount=2, totalCount=4, missingCount=2, canMake=False, shortCount=2,
        unknownCount=0, ingredients=[
            {"onHand": False, "quantity": "enough", "basis": "assumed"},
            {"onHand": False, "quantity": "short", "basis": None},
            {"onHand": True, "quantity": "short", "basis": "compared"},
            {"onHand": True, "quantity": "enough", "basis": "compared"}])

    assert said == ("You could make Pancakes — you have 3 of 4 ingredients. "
                    "There isn't enough of 1 of them.")


def test_speech_says_when_water_stands_in_for_something():
    water = {"ingredient": "1 l stock or water", "onHand": False,
             "quantity": "enough", "basis": "assumed",
             "reason": "made_with_water", "reasonText":
             "myMeal found no stock, so this would be made with water."}
    plain = {**water, "ingredient": "1 cup water",
             "reason": "tap_water_assumed", "reasonText": "Tap water is assumed."}

    assert _spoken(canMake=True, ingredients=[plain, water]) == (
        "You can make Pancakes with what you have. For 1 l stock or water: "
        "myMeal found no stock, so this would be made with water.")
    assert _spoken(canMake=True, ingredients=[plain]) == (
        "You can make Pancakes with what you have.")


def test_speech_says_why_it_could_not_check():
    said = _spoken(canMake=False, shortCount=0, missingCount=0, unknownCount=2,
                   ingredients=[
        {"ingredient": "2 eggs", "quantity": "enough", "reasonText": None},
        {"ingredient": "200 g butter", "quantity": "unknown", "reasonText":
         "You have Lurpak Spreadable, but myMeal can't tell which food it is. "
         "Choose its food in Edibl."},
        {"ingredient": "5 g salt", "quantity": "unknown", "reasonText": "No."}])

    assert said == (
        "You could make Pancakes — you have 3 of 3 ingredients. "
        "I couldn't check the amount of 2. For 200 g butter: You have Lurpak "
        "Spreadable, but myMeal can't tell which food it is. Choose its food "
        "in Edibl.")


def test_speech_does_not_call_it_makeable_when_all_is_on_hand_but_one_is_short():
    """3 of 3 and nothing unchecked: the count alone would say yes."""
    said = _spoken(canMake=False, shortCount=1, missingCount=0, unknownCount=0)

    assert said == ("You could make Pancakes — you have 3 of 3 ingredients. "
                    "There isn't enough of 1 of them.")


def test_speech_reads_out_the_first_of_the_five_it_was_handed():
    """The integration asks for `limit: 5` and speaks the first, in the order
    myMeal ranked them: what can be made, then the most on hand."""
    five = [{"name": "Honey Milk", "haveCount": 2, "totalCount": 2,
             "canMake": True},
            {"name": "Custard", "haveCount": 3, "totalCount": 4},
            {"name": "Flatbread", "haveCount": 2, "totalCount": 3},
            {"name": "Pancakes", "haveCount": 2, "totalCount": 4},
            {"name": "Big Batch", "haveCount": 1, "totalCount": 4}]

    said = services.speak_suggestions({"status": "ok", "suggestions": five})
    assert said == ("You can make Honey Milk with what you have. "
                    "I found 5 options in total.")

    nearly = services.speak_suggestions({"status": "ok",
                                         "suggestions": five[1:]})
    assert nearly == ("You could make Custard — you have 3 of 4 ingredients. "
                      "I found 4 options in total.")


def test_speech_does_not_count_a_missing_ingredient_twice():
    """`shortCount` includes the ones not on hand, which '2 of 3' already said."""
    said = _spoken(haveCount=2, canMake=False, shortCount=1, missingCount=1,
                   unknownCount=0)

    assert said == "You could make Pancakes — you have 2 of 3 ingredients."


def test_speech_is_unchanged_against_a_mymeal_without_the_new_fields():
    assert _spoken() == "You could make Pancakes — you have 3 of 3 ingredients."
