import { describe, it, expect } from 'vitest'
import { amountOf, rowToDisplay, ingredientToRow, rowToPayload, withLine } from '../ingredientEdit'

// Regression guard for the edit round-trip. The editor rebuilds every
// ingredient from rows on save, so any serialized field ingredientToRow drops
// (or rowToPayload doesn't send back) is silently WIPED by an unrelated edit.
// `section` shipped exactly that bug: imported "For the drizzle" groupings
// evaporated the first time edit was opened and saved.

const roundTrip = (ing) => rowToPayload(ingredientToRow(ing), 0)

describe('ingredient edit round-trip', () => {
  it('preserves section and qualifier on a structured ingredient', () => {
    const p = roundTrip({
      quantity: 2, unit: { name: 'tbsp' }, food: { name: 'honey' },
      note: 'runny', qualifier: 'wildflower', section: 'For the drizzle',
    })
    expect(p.section).toBe('For the drizzle')
    expect(p.qualifier).toBe('wildflower')
    expect(p.note).toBe('runny')
    expect(p.quantity).toBe(2)
    expect(p.unit).toBe('tbsp')
    expect(p.food).toBe('honey')
  })

  it('preserves section on a linked-recipe component row', () => {
    const p = roundTrip({
      quantity: 1, unit: { name: 'batch' }, section: 'Base',
      refRecipe: { id: 'r1', name: 'Pizza dough' },
    })
    expect(p.section).toBe('Base')
    expect(p.refRecipeId).toBe('r1')
  })

  it('preserves section on a legacy free-text ingredient', () => {
    const p = roundTrip({ display: 'a splash of olive oil', section: 'For the drizzle' })
    expect(p.section).toBe('For the drizzle')
    expect(p.display).toBe('a splash of olive oil')
  })

  it('sends an empty section, not undefined, when there is none', () => {
    // The API clamps str(section or ""), so '' is the honest "no section".
    const p = roundTrip({ quantity: 1, food: { name: 'egg' } })
    expect(p.section).toBe('')
  })

  // --- the free-text lane ---------------------------------------------------
  // A row the author declared to be prose. The flag and the line itself are two
  // more fields that must survive the rebuild; lose either and the row comes
  // back as a structured one and mints its whole sentence into the Food catalog.

  it('reproduces the free-text lane when editing a free-text ingredient', () => {
    const row = ingredientToRow({
      display: 'a good knob of butter, for finishing', freeText: true,
      food: null, unit: null,
    })
    expect(row.freeText).toBe(true)
    expect(row.display).toBe('a good knob of butter, for finishing')
    // The structured fields stay empty — this row has no food to autocomplete.
    expect(row.food).toBe('')
    expect(row.unit).toBe('')
  })

  it('round-trips a free-text ingredient verbatim, flag intact', () => {
    const line = 'a good knob of butter, for finishing'
    const p = roundTrip({ display: line, freeText: true, food: null, unit: null })

    expect(p.freeText).toBe(true)
    expect(p.display).toBe(line)
    // Empty, so the API has nothing to find-or-create even if the guard moved.
    expect(p.food).toBe('')
    expect(p.unit).toBe('')
  })

  it('does not rebuild a free-text line out of its qty/unit/food parts', () => {
    // rowToDisplay composes "2 tsp cinnamon, ground" for structured rows. Run
    // on prose that would drop every word it has no field for.
    expect(rowToDisplay({ freeText: true, display: 'salt and pepper, to taste' }))
      .toBe('salt and pepper, to taste')
  })

  it('keeps a free-text row out of the structured catalog fields', () => {
    // A row that was structured before the toggle may still carry stale
    // food/unit text. The flag is the author's decision and must win.
    const p = rowToPayload({
      freeText: true, display: 'a splash of olive oil',
      food: 'olive oil', unit: 'tbsp', quantity: '2',
    }, 0)

    expect(p.display).toBe('a splash of olive oil')
    expect(p.food).toBe('')
    expect(p.unit).toBe('')
    expect(p.quantity).toBe(0)
  })

  it.each([
    ['2', 2], ['1.5', 1.5], ['.5', 0.5], [3, 3], ['1/2', 0.5], ['1 1/2', 1.5],
    ['1½', 1.5], ['1 ½', 1.5], ['¼', 0.25], [' 2 ', 2],
    ['', null], [undefined, null], ['2-3', null], ['a few', null],
    ['2 dozen', null], ['1/0', null], ['1 1/0', null], ['11/2', 5.5],
  ])('reads %o in an amount box as %o', (typed, number) => {
    expect(amountOf(typed)).toBe(number)
  })

  it('never sends 0 for an amount somebody typed', () => {
    const sent = (quantity) => rowToPayload({ quantity, food: 'eggs' }, 0).quantity
    expect(sent('1 1/2')).toBe(1.5)
    // The API keeps what is not a number; it can only do that if it gets it.
    expect(sent('2-3')).toBe('2-3')
    expect(sent('a few')).toBe('a few')
    expect(sent('')).toBe(0)
    expect(sent('0')).toBe(0)
  })

  it('leaves a structured row unflagged', () => {
    const p = roundTrip({ quantity: 1, unit: { name: 'cup' }, food: { name: 'flour' } })
    expect(p.freeText).toBe(false)
    expect(p.food).toBe('flour')
  })

  it('does not flag a legacy unparsed line as free text', () => {
    // MUTATION GUARD, mirroring the API's. A food-less legacy row means "an
    // importer could not structure this", and the editor re-parses those on
    // purpose. Inferring the flag from emptiness would silently end that.
    const row = ingredientToRow({ display: 'a splash of olive oil' })
    expect(row.freeText).toBe(false)
  })

  it('rowToDisplay puts the qualifier in front of the food and the note after', () => {
    expect(rowToDisplay({ quantity: '2', unit: 'tsp', food: 'cinnamon',
                          qualifier: 'Vietnamese', note: 'ground' }))
      .toBe('2 tsp Vietnamese cinnamon, ground')
  })
})

// backend/tests/test_editor_round_trip.py runs these same helpers through the
// real API, save after save. Here is what they do, one by one.
describe('a line that says more than its fields', () => {
  const eggs = { display: '2 dozen large eggs', quantity: 2, food: { name: 'eggs' }, note: '' }

  it('is saved as it was while nobody edits the row', () => {
    expect(roundTrip(eggs)).toMatchObject({ display: '2 dozen large eggs', food: 'eggs' })
  })

  // The words in front of the food are in the amount box, so they stay.
  it.each([
    ['quantity', '3', '3 eggs'],
    ['unit', 'box', '2 dozen large box eggs'],
    ['food', 'duck eggs', '2 dozen large duck eggs'],
    ['note', 'beaten', '2 dozen large eggs, beaten'],
  ])('is written again from the fields once the %s changes', (field, value, line) => {
    expect(rowToPayload({ ...ingredientToRow(eggs), [field]: value }, 0).display).toBe(line)
  })

  it('is written again when the row becomes a recipe', () => {
    const row = { ...ingredientToRow(eggs), food: 'Omelette', refRecipeId: 'r1', refRecipeName: 'Omelette' }
    expect(rowToDisplay(row)).toBe('2 dozen large Omelette')
  })

  it('comes back when an edit is undone by hand', () => {
    const row = ingredientToRow(eggs)
    row.note = 'x'
    row.note = ''
    expect(rowToDisplay(row)).toBe('2 dozen large eggs')
  })

  it('is kept on a row that links a recipe', () => {
    const linked = { display: 'a double batch of Pizza Dough', quantity: 2, unit: { name: 'batch' },
                     refRecipe: { id: 'r1', name: 'Pizza Dough' } }
    expect(roundTrip(linked).display).toBe('a double batch of Pizza Dough')
  })

  it('can be given to a row built by other means', () => {
    const row = withLine({ quantity: 1, unit: 'cup', food: 'milk', note: '' }, 'milk (about a cup)')
    expect(rowToDisplay(row)).toBe('milk (about a cup)')
    expect(rowToDisplay({ ...row, quantity: 2 })).toBe('2 cup milk')
  })
})

describe('the amount box of a loaded row', () => {
  const shown = (display, quantity, more = {}) =>
    ingredientToRow({ display, quantity, food: { name: 'eggs' }, note: '', ...more }).quantity

  it.each([
    ['2 dozen eggs', 2, '2 dozen'],
    ['three eggs', 0, 'three'],
    ['a few eggs', 0, 'a few'],
    ['2-3 eggs', 2, '2-3'],
    ['2,5 eggs', 2, '2,5'],
  ])('shows the amount "%s" opens with', (line, number, box) => {
    expect(shown(line, number)).toBe(box)
  })

  it.each([
    ['2 eggs', 2, 2], ['1 1/2 eggs', 1.5, 1.5], ['½ eggs', 0.5, 0.5], ['eggs', 0, ''],
    ['eggs, to taste', 0, ''],
  ])('shows the number for "%s"', (line, number, box) => {
    expect(shown(line, number)).toBe(box)
  })

  it('reads past the unit, the qualifier and the note', () => {
    const more = { unit: { name: 'tin' }, qualifier: 'plum', note: 'drained (well)' }
    expect(shown('2 x 400g tin plum eggs, drained (well)', 2, more)).toBe('2 x 400g')
  })

  it('keeps those words when another field is edited', () => {
    const row = { ...ingredientToRow({ display: '2 dozen eggs', quantity: 2, food: { name: 'egg' }, note: '' }), note: 'beaten' }
    expect(rowToPayload(row, 0)).toMatchObject({ quantity: '2 dozen', display: '2 dozen egg, beaten' })
  })
})
