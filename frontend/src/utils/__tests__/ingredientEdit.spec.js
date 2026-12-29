import { describe, it, expect, vi } from 'vitest'
import {
  amountOf, besideLine, claimInLine, droppedFrom, ingredientToRow, isFilled, isRewritten, parsedRows, readRows,
  readingOf, rowToDisplay, rowToPayload, settleRows, tidiedRow, tidiedRows,
} from '../ingredientEdit'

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

// backend/tests/test_editor_grid.py runs these same helpers through the real
// API: every line the pantry tests know, by every way in, by every edit. Here
// is what they do, one by one.
const eggs = (display, more = {}) => ({ display, quantity: 2, unit: null, food: { name: 'egg' }, note: '', ...more })
const edited = (ing, edit) => rowToPayload({ ...ingredientToRow(ing), ...edit }, 0)

describe('a line that says more than its fields', () => {
  it('is saved as it was while nobody edits the row', () => {
    expect(roundTrip(eggs('2 dozen large eggs'))).toMatchObject(
      { display: '2 dozen large eggs', food: 'egg', quantity: 2 })
  })

  it.each([
    ['quantity', '3', '3 large eggs, beaten'],
    ['unit', 'box', '2 dozen box large eggs, beaten'],
    ['food', 'duck eggs', '2 dozen large duck eggs, beaten'],
    ['note', 'whisked', '2 dozen large eggs, beaten, whisked'],
    ['section', 'Top', '2 dozen large eggs, beaten'],
  ])('keeps every other word when the %s is edited', (field, value, line) => {
    expect(edited(eggs('2 dozen large eggs, beaten'), { [field]: value }).display).toBe(line)
  })

  it('sends the stored amount back while the amount box is left alone', () => {
    expect(edited(eggs('2 dozen eggs'), { note: 'beaten' })).toMatchObject(
      { quantity: 2, display: '2 dozen eggs, beaten' })
    expect(edited(eggs('2 dozen eggs'), { quantity: '3 dozen' })).toMatchObject(
      { quantity: '3 dozen', display: '3 dozen eggs' })
  })

  it.each([
    // [ingredient, edit, line]
    [{ display: '200g flour', quantity: 200, unit: 'g', food: 'flour' }, { quantity: '300' }, '300g flour'],
    [{ display: '200g flour', quantity: 200, unit: 'g', food: 'flour' }, { quantity: 'a few' }, 'a few g flour'],
    [{ display: '200g flour', quantity: 200, unit: 'g', food: 'flour' }, { unit: 'cup' }, '200 cup flour'],
    [{ display: '1½ cups plain flour', quantity: 1.5, unit: 'cup', food: 'flour' }, { unit: 'g' }, '1½ g plain flour'],
    [{ display: 'a pinch of salt', quantity: 0, unit: 'pinch', food: 'salt' }, { unit: '' }, 'a salt'],
    [{ display: 'a pinch of salt', quantity: 0, unit: 'pinch', food: 'salt' }, { food: 'pepper' }, 'a pinch of pepper'],
    [{ display: 'salt, to taste', quantity: 0, food: 'salt' }, { quantity: '1', unit: 'tsp' }, '1 tsp salt, to taste'],
    [{ display: '2 eggs, beaten', quantity: 2, food: 'egg', note: 'beaten' }, { note: '' }, '2 eggs'],
    [{ display: '2 eggs (beaten), cold', quantity: 2, food: 'egg', note: 'beaten' }, { note: '' }, '2 eggs, cold'],
    [{ display: '2 eggs, beaten', quantity: 2, food: 'egg', note: 'beaten' }, { quantity: '' }, 'eggs, beaten'],
    [{ display: '1 tin plums, drained (well)', quantity: 1, unit: 'tin', food: 'plum', note: 'drained (well)' },
      { note: 'rinsed' }, '1 tin plums, rinsed'],
    [{ display: '1 chopped onion', quantity: 1, food: 'onion', note: 'chopped' }, { note: 'diced' }, '1 diced onion'],
    [{ display: '3 garlic cloves', quantity: 3, unit: 'clove', food: 'garlic' }, { food: 'shallot' }, '3 shallot cloves'],
    [{ display: '1 tbsp. oil', quantity: 1, unit: 'tbsp', food: 'oil' }, { unit: 'tsp' }, '1 tsp oil'],
    [{ display: '2 tbsp purée', quantity: 2, unit: 'tbsp', food: 'puree' }, { quantity: '3' }, '3 tbsp purée'],
  ])('%o with %o reads "%s"', (ing, edit, line) => {
    const row = ingredientToRow(ing)
    expect(row.asWritten).toBe(false)
    expect(rowToDisplay({ ...row, ...edit })).toBe(line)
  })

  it('has its one-word food under the name the line gives it', () => {
    const shrimp = { display: '2 dozen shrimp', quantity: 2, food: 'prawn' }
    expect(ingredientToRow(shrimp)).toMatchObject({ quantity: '2 dozen', food: 'prawn', asWritten: false })
    expect(edited(shrimp, { note: 'raw' }).display).toBe('2 dozen shrimp, raw')
    expect(edited(shrimp, { food: 'squid' }).display).toBe('2 dozen squid')
  })

  it('comes back when an edit is undone by hand', () => {
    const row = ingredientToRow(eggs('2 dozen large eggs'))
    row.note = 'x'
    row.note = ''
    expect(rowToDisplay(row)).toBe('2 dozen large eggs')
  })

  it('says so, for the row to show', () => {
    expect(ingredientToRow(eggs('2 dozen eggs, beaten')).loaded.saysMore).toBe(true)
    expect(ingredientToRow(eggs('2 dozen eggs')).loaded.saysMore).toBe(false)
  })
})

describe('the amount box of a loaded row', () => {
  const shown = (display, quantity, more = {}) => ingredientToRow(eggs(display, { quantity, ...more })).quantity

  it.each([
    ['2 dozen eggs', 2, '2 dozen'], ['2 dozen eggs, beaten', 2, '2 dozen'],
    ['three eggs', 0, 'three'], ['a few eggs', 0, 'a few'], ['2-3 eggs', 2, '2-3'],
  ])('shows the amount "%s" opens with', (line, number, box) => {
    expect(shown(line, number)).toBe(box)
  })

  it.each([
    ['2 eggs', 2, 2], ['1 1/2 eggs', 1.5, 1.5], ['½ eggs', 0.5, 0.5], ['eggs', 0, ''],
    ['eggs, to taste', 0, ''], ['- 2 eggs', 2, 2],
  ])('shows the number for "%s"', (line, number, box) => {
    expect(shown(line, number)).toBe(box)
  })

  it('reads past the unit, the qualifier and the note', () => {
    const more = { unit: { name: 'tin' }, qualifier: 'plum', note: 'drained (well)' }
    expect(shown('2 x 400g tin plum eggs, drained (well)', 2, more)).toBe('2 x 400g')
  })
})

describe('a line that cannot be split', () => {
  it.each([
    ['an amount behind the food', { display: 'flour, 500 g', quantity: 500, unit: 'g', food: 'flour' }],
    ['an amount no box holds', { display: 'flour (500 g)', quantity: 0, food: 'flour' }],
    ['another amount than the stored one', { display: '3 eggs', quantity: 2, food: 'egg' }],
    ['half a number', { display: '2,5 eggs', quantity: 2, food: '5 eggs' }],
    ['a unit it does not name', { display: '2 eggs', quantity: 2, unit: 'g', food: 'egg' }],
    ['a food it calls something else', { display: '2 large spring onions', quantity: 2, food: 'green onion' }],
    ['the food twice', { display: '1 lemon, plus 1 lemon to serve', quantity: 1, food: 'lemon' }],
    ['a note in pieces', { display: '2 finely sliced eggs, chopped', quantity: 2, food: 'egg', note: 'finely chopped' }],
    ['a variety it does not say', { display: '200 g cheddar', quantity: 200, unit: 'g', food: 'cheddar', qualifier: 'vegan' }],
    ['an amount in the food', { display: '2 dozen eggs', quantity: 2, food: 'dozen eggs' }],
    ['an open bracket', { display: '2 eggs [plus 3]', quantity: 2, food: 'eggs [plus' }],
    ['no food', { display: '2 large ones', quantity: 2, food: null }],
  ])('is edited whole: %s', (_, ing) => {
    const row = ingredientToRow(ing)
    expect(row).toMatchObject({ asWritten: true, display: ing.display })
    // ...and is sent back exactly as it came.
    expect(rowToPayload(row, 0)).toMatchObject({
      display: ing.display, quantity: ing.quantity, unit: ing.unit || '', food: ing.food || '',
      note: ing.note || '', qualifier: ing.qualifier || '', freeText: false })
  })

  const onions = { display: '2 large spring onions', quantity: 2, food: 'green onion', section: 'Top' }
  const parse = async (lines) => lines.map((display) => ({ display, quantity: 3, unit: '', food: 'spring onions', note: '' }))

  it('is read again once its text is edited', async () => {
    const row = { ...ingredientToRow({ ...onions, display: 'onions, 2 large', food: 'onion' }), display: '3 spring onions' }
    expect(isRewritten(row)).toBe(true)
    const [settled] = await settleRows([row], parse)
    expect(rowToPayload(settled, 0)).toMatchObject(
      { display: '3 spring onions', quantity: 3, food: 'spring onions', section: 'Top' })
  })

  it('never sends the old amount or food beside new text', async () => {
    const row = { ...ingredientToRow({ ...onions, display: 'onions, 2 large', food: 'onion' }), display: '3 leeks' }
    const [kept] = await settleRows([row], async () => { throw new Error('offline') })
    expect(rowToPayload(kept, 0)).toMatchObject({ display: '3 leeks', quantity: 0, unit: '', food: '' })
  })

  it('keeps the variety and note its text does not say', async () => {
    const row = ingredientToRow({ display: '200 g cheddar', quantity: 200, unit: 'g',
                                  food: 'cheddar', qualifier: 'vegan', note: 'grated' })
    expect(besideLine(row).map((b) => b.text)).toEqual(['vegan', 'grated'])
    const rewritten = { ...row, display: '250 g cheddar' }
    expect(rowToPayload(rewritten, 0)).toMatchObject({ qualifier: 'vegan', note: 'grated' })
    const [settled] = await settleRows([rewritten], async (lines) => lines.map(
      (display) => ({ display, quantity: 250, unit: 'g', food: 'cheddar', note: '' })))
    expect(rowToPayload(settled, 0)).toMatchObject({ quantity: 250, qualifier: 'vegan', note: 'grated' })
  })

  // --- what the line does not say (#137) ---
  const oat = { display: '250 ml whole milk', quantity: 250, unit: 'ml', food: 'oat milk', note: 'with almonds' }
  const reads = (food, more) => async (lines) => lines.map(
    (display) => ({ display, quantity: 300, unit: 'ml', food, note: '', ...more }))

  it.each([
    ['a food', oat, '300 ml whole milk', reads('whole milk'), { food: 'oat milk', note: 'with almonds' }],
    ['a food that nobody could judge', oat, '300 ml skimmed milk', async () => { throw new Error('offline') },
      { food: 'oat milk', note: 'with almonds' }],
    ['a variety with a word in common', { display: '250 ml milk (3.5% fat)', quantity: 250, unit: 'ml', food: 'milk', qualifier: 'fat free' },
      '300 ml milk (3.5% fat)', reads('milk (3.5% fat)'), { food: 'milk', qualifier: 'fat free' }],
    ['a note with a word in common', { display: '1 cup rice and rice', quantity: 1, unit: 'cup', food: 'rice', note: 'with rice and peanuts' },
      '2 cups rice and rice', reads('rice and rice'), { note: 'with rice and peanuts' }],
  ])('keeps %s when the line is edited', async (_, ing, display, parse, expected) => {
    const [settled] = await settleRows([{ ...ingredientToRow(ing), display }], parse)
    expect(rowToPayload(settled, 0)).toMatchObject({ display, ...expected })
    expect(droppedFrom([settled])).toBe('')
  })

  it('asks about the food with the line and food from before', async () => {
    const parse = vi.fn(reads('whole milk'))
    await settleRows([{ ...ingredientToRow(oat), display: '300 ml whole milk' }], parse)
    expect(parse).toHaveBeenCalledWith(['300 ml whole milk'], [{ display: '250 ml whole milk', food: 'oat milk', qualifier: '', note: 'with almonds' }])
  })

  it('lets the food and variety go when the line names another food, and says so', async () => {
    const row = { ...ingredientToRow({ ...oat, qualifier: 'barista' }), display: '2 tbsp olive oil' }
    const [settled] = await settleRows([row], reads('olive oil', {
      stays: { food: '', qualifier: '', note: 'with almonds' }, gone: ['oat milk', 'barista'] }))
    expect(rowToPayload(settled, 0)).toMatchObject({ food: 'olive oil', qualifier: '', note: 'with almonds' })
    expect(droppedFrom([settled])).toBe('“oat milk” and “barista” went, because the line now says “2 tbsp olive oil”.')
  })

  it('asks about a changed food only when something was said of the old one, and keeps the rows if that fails', async () => {
    const milk = ingredientToRow({ display: '250 ml milk', quantity: 250, unit: 'ml', food: 'milk', note: 'dairy-free' })
    const plain = ingredientToRow({ display: '1 cup rice', quantity: 1, unit: 'cup', food: 'rice' })
    const rows = [{ ...milk, food: 'cheddar' }, { ...plain, food: 'oats' }]
    const asked = []
    expect(await settleRows(rows, async (lines) => { asked.push(...lines); throw new Error('offline') })).toEqual(rows)
    expect(asked).toEqual(['250 ml cheddar'])
  })

  it('tidies only rows with a line of their own, and leaves what got no food', async () => {
    const eggs = ingredientToRow({ display: '2 eggs', quantity: 2, food: 'egg' })
    const prose = ingredientToRow({ display: 'a knob of butter', freeText: true })
    const linked = ingredientToRow({ display: '1 batch sauce', quantity: 1, unit: 'batch', refRecipe: { id: 's', name: 'sauce' } })
    const blank = { ...eggs, loaded: null, quantity: '', food: '' }
    const told = { ...ingredientToRow({ display: '1 lemon', quantity: 1, food: 'lemon' }), dropped: ['lime'] }
    const asked = []
    const { rows, count, said } = await tidiedRows([prose, linked, blank, eggs, told], async (lines) => {
      asked.push(...lines)
      return [{ line: 0, food: 'hen egg', quantity: 2 }, { line: 1, food: ' ' }]
    })
    expect(asked).toEqual(['2 eggs', '1 lemon'])
    expect(rows.map((r) => r.food || r.display)).toEqual(['a knob of butter', 'sauce', '', 'hen egg', 'lemon'])
    expect([count, droppedFrom(rows)]).toEqual([1, ''])
    expect(said).toContain('1 line was left as before')
    expect(await tidiedRows([prose], () => { throw new Error('nothing to ask') })).toBe(null)
  })

  it('names a claim in a food that it left out, and does not call it no clear answer', async () => {
    const eggs = ingredientToRow({ display: '2 eggs', quantity: 2, food: 'egg' })
    const { rows, count, said } = await tidiedRows([eggs],
      async () => [{ line: 0, food: '', invented: ['vegan egg'] }])
    expect([rows[0].food, count]).toEqual(['egg', 0])
    expect(said).toBe('The AI added “vegan egg” for “2 eggs”. The line doesn\'t say that, so it was left out.')
  })

  it.each([
    ['250 ml milk (dairy-free)', 'milk', 'cheddar', 'dairy-free'],
    ['250 ml milk, without nuts or soy, warm', 'milk', 'cheddar', 'without nuts or soy'],
    ['250 ml milk (vegan)', 'milk', 'milk', ''],                 // the same food
    ['250 ml milk (vegan)', 'milk', '', ''],
    ['250 ml milk', 'milk', 'vegan cheddar', ''],                // said of the new one
    ['250 ml milk (not vegan)', 'milk', 'cheddar', ''],
    ['2 eggs (organic free-range)', 'eggs', 'duck eggs', ''],
  ])('knows what “%s” still claims when “%s” becomes “%s”', (display, food, now, claim) => {
    const row = ingredientToRow({ display, quantity: parseFloat(display), unit: display.includes('ml') ? 'ml' : '', food })
    expect(row.asWritten).toBeFalsy()
    expect(claimInLine({ ...row, food: now })).toBe(claim)
  })

  it('does not ask about a note that goes by itself, or about a line kept as text', () => {
    const row = ingredientToRow({ display: '250 ml milk, dairy-free', quantity: 250, unit: 'ml', food: 'milk', note: 'dairy-free' })
    expect(claimInLine({ ...row, food: 'cheddar' })).toBe('')
    expect(claimInLine({ ...row, asWritten: true, display: 'vegan', food: 'x' })).toBe('')
  })

  it('does not put back what went because the new line looks like it', async () => {
    const row = { ...ingredientToRow({ ...oat, note: 'dairy-free' }), display: '200 g cheddar (dairy-free)' }
    const [settled] = await settleRows([row], reads('cheddar', {
      stays: { food: '', qualifier: '', note: '' }, gone: ['oat milk', 'dairy-free'] }))
    expect(settled.note).toBe('')
  })

  it('takes out what somebody took out, and nothing else', async () => {
    const row = ingredientToRow({ ...oat, qualifier: 'barista' })
    expect(besideLine({ ...row, out: ['food'] })).toEqual([
      { field: 'food', text: 'oat milk', out: true }, { field: 'qualifier', text: 'barista', out: false },
      { field: 'note', text: 'with almonds', out: false }])
    // Its food is the line's own then.
    const [plain] = await settleRows([{ ...row, out: ['food'] }], reads('whole milk'))
    expect(rowToPayload(plain, 0)).toMatchObject({ food: 'whole milk', qualifier: 'barista', note: 'with almonds' })
    const asked = () => { throw new Error('not asked') }
    const [bare] = await settleRows([{ ...row, out: ['qualifier', 'note'] }], asked)
    expect(rowToPayload(bare, 0)).toMatchObject({ quantity: 250, food: 'oat milk', qualifier: '', note: '' })
    const [both] = await settleRows([{ ...row, display: '1 l whole milk', out: ['qualifier', 'note'] }], reads('whole milk'))
    expect(rowToPayload(both, 0)).toMatchObject({ food: 'oat milk', qualifier: '', note: '' })
    const offline = await settleRows([{ ...row, out: ['food'] }], async () => { throw new Error('offline') })
    expect(rowToPayload(offline[0], 0)).toMatchObject({ food: '', qualifier: 'barista' })
    expect(readingOf({ ...row, out: ['food', 'qualifier'] })).toBe('')
    expect(readingOf({ ...row, out: ['qualifier'] })).toBe('250 ml oat milk')
  })

  it('shows only what adds a word that says something', () => {
    const row = ingredientToRow({ display: 'butter, 1 cup', quantity: 1, unit: 'cup', food: 'the butter', note: 'vegan' })
    expect(besideLine(row).map((b) => b.text)).toEqual(['vegan'])
  })

  it('never calls a linked recipe the food its line does not say', () => {
    const row = ingredientToRow({ display: 'some sauce for it', refRecipe: { id: 's', name: 'Peanut mix' } })
    expect(besideLine(row)).toEqual([])
  })

  it('keeps through Tidy what the model was not shown', () => {
    const tidied = (ing, proposed) => rowToPayload(tidiedRow(ingredientToRow(ing), proposed), 0)
    const milk = { quantity: 2, unit: 'cup', food: 'milk', note: '', qualifier: 'whole' }
    expect(tidied({ display: '2 cups milk', quantity: 2, unit: 'cup', food: 'oat milk' }, milk))
      .toMatchObject({ display: '2 cups milk', food: 'oat milk', qualifier: '' })
    expect(tidied({ display: '1 cup butter', quantity: 1, unit: 'cup', food: 'butter', qualifier: 'vegan' },
      { quantity: 1, unit: 'cup', food: 'butter', qualifier: '', note: '' }))
      .toMatchObject({ food: 'butter', qualifier: 'vegan' })
    // (Not twice, when the model guessed the same.)
    expect(tidied({ display: '1 cup butter', quantity: 1, unit: 'cup', food: 'butter', note: 'cold' },
      { quantity: 1, unit: 'cup', food: 'butter', note: 'cold, cubed' })).toMatchObject({ note: 'cold, cubed' })
    // What the line says is the model's to sort.
    expect(tidied({ display: '2 cups whole milk', quantity: 2, unit: 'cup', food: 'whole milk' }, milk))
      .toMatchObject({ food: 'milk', qualifier: 'whole' })
    expect(tidiedRow({ ...ingredientToRow(oat), out: ['food', 'note'] }, milk)).toMatchObject({ food: 'milk', note: '' })
  })

  it('leaves the rows nobody rewrote alone', async () => {
    const rows = [ingredientToRow(onions), ingredientToRow(eggs('2 dozen eggs'))]
    expect(await settleRows(rows, () => { throw new Error('not asked') })).toBe(rows)
  })

  it('says how it is read', () => {
    expect(readingOf(ingredientToRow(onions))).toBe('2 green onion')
    expect(readingOf(ingredientToRow({ display: 'three eggs' }))).toBe('')
  })
})

describe('one builder for every way in', () => {
  const line = '2 dozen eggs, beaten'

  it('makes the same row of a recipe and of the snapshot of an experiment', () => {
    const live = { display: line, quantity: 2, unit: { name: 'box' }, food: { name: 'egg' }, note: '', qualifier: '' }
    const snapshot = { ...live, unit: 'box', food: 'egg', refRecipeId: null, freeText: false }
    expect(ingredientToRow(snapshot)).toEqual(ingredientToRow(live))
    const flour = { ...snapshot, display: '200 g flour', quantity: 200, unit: 'g', food: 'flour' }
    expect(ingredientToRow(flour)).toMatchObject({ asWritten: false, unit: 'g', food: 'flour' })
  })

  it('keeps the line of a paste, and only the food in the food box', () => {
    const [row] = parsedRows([{ display: line, quantity: 2, unit: '', food: 'dozen eggs, beaten', note: '' }])
    expect(row).toMatchObject({ quantity: '2 dozen', food: 'eggs', asWritten: false })
    expect(rowToPayload(row, 0).display).toBe(line)
  })

  it.each([
    [{ display: 'About 2 cups of milk', quantity: 2, unit: 'cup', food: 'About of milk', prefix: 'About' }, 'milk'],
    [{ display: '2 good knobs of butter', quantity: 2, unit: '', food: 'good knobs of butter' }, ''],
    [{ display: '2 x 400g tins tomatoes', quantity: 2, unit: '', food: 'x 400g tins tomatoes' }, ''],
    [{ display: 'three eggs', quantity: 0, unit: '', food: 'three eggs' }, ''],
    [{ display: '100g 70% chocolate', quantity: 100, unit: 'g', food: '70% chocolate' }, '70% chocolate'],
  ])('reads %o as the food "%s"', (parsed, food) => {
    expect(parsedRows([{ note: '', ...parsed }])[0]).toMatchObject({ food, asWritten: !food })
  })

  it('parses a line an import left without a food, and keeps it if it cannot', async () => {
    const legacy = [{ display: '1 cup milk, warm', quantity: 1, unit: { name: 'cup' }, food: null, note: 'organic', section: 'A' }]
    const [row] = await readRows(legacy, async () => [
      { display: '1 cup milk, warm', quantity: 1, unit: 'cup', food: 'milk, warm', note: 'optional' }])
    expect(row).toMatchObject({ food: 'milk', note: 'organic, optional', section: 'A' })
    expect(rowToDisplay(row)).toBe('1 cup milk, warm')
    const [kept] = await readRows(legacy, async () => { throw new Error('offline') })
    expect(rowToPayload(kept, 0)).toMatchObject(
      { display: '1 cup milk, warm', quantity: 1, unit: 'cup', food: '', note: 'organic' })
  })

  it('never parses the author\'s own prose', async () => {
    const rows = await readRows([{ display: 'a knob of butter', freeText: true }],
      () => { throw new Error('not asked') })
    expect(rows[0]).toMatchObject({ freeText: true, display: 'a knob of butter' })
  })

  it('keeps the line, section and unsaid note through Tidy and an import review', () => {
    const was = ingredientToRow(eggs(line, { note: 'cold', section: 'Top' }))
    const row = tidiedRow(was, { display: '2 eggs', quantity: 24, unit: '', food: 'egg', note: 'beaten', qualifier: '' })
    expect(rowToPayload(row, 0)).toMatchObject({ display: line, food: 'egg', note: 'beaten, cold', section: 'Top' })
    expect(tidiedRow(was, { food: '' })).toBe(was)
  })

  it('keeps every row that says something', () => {
    expect([{ food: 'x' }, { quantity: 1 }, { refRecipeId: 'r' }, { freeText: true, display: 'x' },
            { asWritten: true, display: 'x' }].every(isFilled)).toBe(true)
    expect([{ food: ' ' }, { freeText: true, display: '', food: 'x' }, { asWritten: true, display: ' ', food: 'x' },
            { note: 'x' }].some(isFilled)).toBe(false)
  })
})

describe('a line shown otherwise than it is stored', () => {
  const stored = { display: '2 cups flour', quantity: 2 }

  it.each([
    ['with a weight', { display: '2 cups flour (250 g)', quantity: 2, unit: { name: 'cup' }, food: { name: 'flour' } }],
    ['scaled', { display: '4 cups flour', quantity: 4, unit: { name: 'cup' }, food: { name: 'flour' } }],
    ['as prose', { display: '2 cups flour (250 g)', quantity: 2, freeText: true }],
    ['as a line no box fits', { display: '2 cups flour (250 g)', quantity: 2, food: null }],
  ])('is edited and sent as stored: %s', (_, shown) => {
    const payload = rowToPayload(ingredientToRow({ ...shown, stored }), 0)
    expect(payload.display).toBe('2 cups flour')
    expect(payload.quantity).toBe(shown.freeText ? 0 : 2)
  })
})

describe('a text row whose line was edited, when nothing can read it', () => {
  const failing = () => Promise.reject(new Error('offline'))
  const rewritten = async (qualifier) => {
    const row = ingredientToRow({ display: 'strong flour, 500 g', quantity: 500, unit: 'g', food: 'flour', qualifier })
    expect(row.asWritten).toBe(true)
    const [settled] = await settleRows([{ ...row, display: 'flour, 400 g' }], failing)
    return rowToPayload(settled, 0)
  }

  it('drops a variety that only the old line said, and keeps one it never did', async () => {
    expect(await rewritten('strong')).toMatchObject({ display: 'flour, 400 g', qualifier: '' })
    expect(await rewritten('organic')).toMatchObject({ display: 'flour, 400 g', qualifier: 'organic' })
  })
})

it('edits the note where it stands last, when the line says it twice', () => {
  const row = ingredientToRow({ display: '1 chopped onion, chopped', quantity: 1, food: 'onion', note: 'chopped' })
  expect(rowToDisplay({ ...row, note: 'diced' })).toBe('1 chopped onion, diced')
})

describe('a row that links a recipe', () => {
  const dough = { display: 'a double batch of Pizza Dough, rested', quantity: 2, unit: { name: 'batch' },
                  refRecipe: { id: 'r1', name: 'Pizza Dough' } }

  it('keeps its line, and only its amount changes with the stepper', () => {
    expect(roundTrip(dough).display).toBe(dough.display)
    const row = ingredientToRow(dough)
    expect(row.quantity).toBe(2)
    expect(rowToDisplay({ ...row, quantity: '2.5' })).toBe('2.5 batch of Pizza Dough, rested')
  })

  it('takes its name from the line when it comes from a snapshot', () => {
    const row = ingredientToRow({ display: '2 batches of Pizza Dough, rested', quantity: 2, unit: 'batch',
                                  food: '', note: 'rested', refRecipeId: 'r1' })
    expect(row).toMatchObject({ refRecipeName: 'Pizza Dough', refRecipeId: 'r1', asWritten: false })
    expect(rowToPayload(row, 0)).toMatchObject({ display: '2 batches of Pizza Dough, rested', refRecipeId: 'r1' })
  })

  it('is edited whole when the recipe has another name now', () => {
    const row = ingredientToRow({ ...dough, refRecipe: { id: 'r1', name: 'Neapolitan Base' } })
    expect(row).toMatchObject({ asWritten: true, refRecipeId: 'r1' })
  })
})

describe('a gap that parts two foods', () => {
  // The allergen check reads "rice  milk" as two foods and "rice milk" as one.
  const lines = ['rice, milk', 'rice\tmilk', 'rice  milk', 'butter, beans']

  it('is kept while nobody edits the row, and when its amount is edited', () => {
    for (const line of lines) {
      const row = ingredientToRow({ display: `1 cup ${line}`, quantity: 1, unit: 'cup', food: line })
      expect(rowToDisplay(row)).toBe(`1 cup ${line}`)
      expect(rowToDisplay({ ...row, quantity: '2' })).toBe(`2 cup ${line}`)
    }
  })

  it('is kept in a line that is typed or pasted, and in free text', () => {
    for (const line of lines) {
      expect(rowToDisplay(ingredientToRow({ display: line, freeText: true }))).toBe(line)
      expect(rowToDisplay({ quantity: '1', unit: 'cup', food: line })).toBe(`1 cup ${line}`)
      const [row] = parsedRows([{ display: line, quantity: 0, unit: '', food: line, note: '' }])
      expect(rowToDisplay(row)).toBe(line)
    }
  })
})
