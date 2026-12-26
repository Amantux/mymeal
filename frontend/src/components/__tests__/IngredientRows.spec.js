import { afterEach, describe, expect, test, vi } from 'vitest'
import { flushPromises, mount as vueMount } from '@vue/test-utils'

// Mock the API + UI store the component pulls in on mount.
vi.mock('../../api', () => ({
  api: {
    get: vi.fn((path) => {
      if (path === '/foods') return Promise.resolve([{ name: 'flour' }, { name: 'sugar' }])
      if (path === '/units') return Promise.resolve([{ name: 'cup' }, { name: 'tsp' }])
      if (path.startsWith('/search')) return Promise.resolve({ results: [{ id: 'r1', name: 'Garlic Confit' }] })
      return Promise.resolve([])
    }),
    post: vi.fn((path, body) => {
      // Confident matches only, keyed by the text the caller sent — the shape
      // the real endpoint returns.
      if (path === '/recipes/component-suggestions') {
        const matches = {}
        for (const t of body?.texts || []) {
          if (t.toLowerCase() === 'garlic confit') {
            matches[t] = { id: 'r1', name: 'Garlic Confit', slug: 'garlic-confit',
                           matchedOn: 'name', score: 100 }
          }
        }
        return Promise.resolve({ matches })
      }
      if (path === '/recipes/parse') {
        return Promise.resolve({ ingredients: [
          { quantity: 2, unit: 'cup', food: 'flour' },
          { quantity: 1, unit: 'tsp', food: 'salt' },
        ] })
      }
      return Promise.resolve({})
    }),
  },
}))
vi.mock('../../stores/ui', () => ({ useUI: () => ({ toast: vi.fn(), error: vi.fn() }) }))

import IngredientRows from '../IngredientRows.vue'
import { ingredientToRow, rowToPayload } from '../../utils/ingredientEdit'

// Mount tracking with teardown. The component keeps two debounce timers alive
// (400 ms suggestion refresh, 200 ms picker search) and only clears them in
// onBeforeUnmount. A wrapper that outlives its test lets one of those timers
// fire after the file's jsdom environment is torn down; the re-render it
// triggers then patches a v-model input against missing DOM globals — an
// unhandled rejection that fails the whole run even when every assertion
// passed. Unmounting after each test closes that window.
const mounted = []
const mount = (...args) => {
  const w = vueMount(...args)
  mounted.push(w)
  return w
}
afterEach(() => {
  while (mounted.length) mounted.pop().unmount()
})

const lastEmit = (w) => w.emitted('update:modelValue').at(-1)[0]
const mountIt = (rows) => mount(IngredientRows, { props: { modelValue: rows } })

describe('IngredientRows', () => {
  test('batch stepper for a component row steps in 0.5 increments (min 0.5)', async () => {
    const w = mountIt([{ quantity: '1', unit: 'batch', food: 'Garlic Confit',
                         note: '', refRecipeId: 'r1', refRecipeName: 'Garlic Confit' }])
    await flushPromises()
    const plus = w.get('[aria-label="More batches"]')
    const minus = w.get('[aria-label="Fewer batches"]')
    await plus.trigger('click')
    expect(w.get('.bval').text()).toBe('1.5')
    await plus.trigger('click')
    expect(w.get('.bval').text()).toBe('2')
    await minus.trigger('click')
    await minus.trigger('click')
    await minus.trigger('click')
    await minus.trigger('click') // would go below 0.5 → clamps
    expect(w.get('.bval').text()).toBe('0.5')
  })

  test('a component row shows the linked recipe (read-only), not a food input', async () => {
    const w = mountIt([{ quantity: '1', refRecipeId: 'r1', refRecipeName: 'Garlic Confit' }])
    await flushPromises()
    expect(w.find('.food-ref').exists()).toBe(true)
    expect(w.get('.food-ref').text()).toContain('Garlic Confit')
  })

  test('Paste list parses lines into rows via /recipes/parse', async () => {
    const w = mountIt([{ quantity: '', unit: '', food: '', note: '' }])
    await flushPromises()
    await w.get('.head .ghost').trigger('click') // toggle Paste list
    await w.get('.paste textarea').setValue('2 cups flour\n1 tsp salt')
    await w.get('.paste button:not(.ghost)').trigger('click') // "Add to rows"
    await flushPromises()
    const rows = lastEmit(w)
    expect(rows.map((r) => r.food)).toEqual(['flour', 'salt'])
    expect(rows[0].quantity).toBe(2)
  })

  test('add ingredient appends a blank row', async () => {
    const w = mountIt([{ food: 'flour', quantity: '2' }])
    await flushPromises()
    await w.findAll('.add')[0].trigger('click') // "＋ Add ingredient"
    expect(lastEmit(w).length).toBe(2)
  })

  // Regression for the proxy-identity infinite-loop: echoing our emitted array
  // back must not re-seed/thrash.
  test('stable when the parent echoes the same content back', async () => {
    const w = mountIt([{ food: 'flour', quantity: '2' }])
    await flushPromises()
    await w.findAll('.add')[0].trigger('click')
    const echoed = lastEmit(w)
    const before = w.emitted('update:modelValue').length
    await w.setProps({ modelValue: echoed })
    await flushPromises()
    expect(w.findAll('.ing-row').length).toBe(2)
    expect(w.emitted('update:modelValue').length).toBeLessThanOrEqual(before + 1)
  })
})

describe('qualifier round-trip', () => {
  // The editor rebuilds `display` from these fields on every save, so a field
  // missing from the blank row is DESTROYED the first time someone edits an
  // unrelated part of the recipe. Proven in a browser: dropping `qualifier`
  // from the row turned "2 tsp Vietnamese cinnamon" into "2 tsp cinnamon"
  // after changing only the serving count.
  test('a qualifier handed in survives being emitted back', async () => {
    const wrapper = mount(IngredientRows, {
      props: {
        modelValue: [{ quantity: 2, unit: 'tsp', food: 'cinnamon',
                       note: '', qualifier: 'Vietnamese' }],
      },
    })
    await flushPromises()

    const emitted = wrapper.emitted('update:modelValue')
    const rows = emitted ? emitted[emitted.length - 1][0] : wrapper.props('modelValue')
    expect(rows[0].qualifier).toBe('Vietnamese')
  })

  test('the blank row declares qualifier so it is never dropped', async () => {
    // Rows are built as { ...blank(), ...r }: a key absent from blank() is
    // absent from every row, whatever the parent passed.
    const wrapper = mount(IngredientRows, { props: { modelValue: [] } })
    await flushPromises()
    wrapper.vm.rows.forEach((r) => expect(r).toHaveProperty('qualifier'))
  })
})

describe('IngredientRows keyboard + undo', () => {
  test('Enter on a field inserts a row directly beneath, not at the end', async () => {
    const w = mount(IngredientRows, {
      props: { modelValue: [{ food: 'flour' }, { food: 'salt' }] },
    })
    await w.findAll('input[aria-label="Quantity"]')[0].trigger('keydown', { key: 'Enter' })

    const foods = w.emitted('update:modelValue').at(-1)[0].map((r) => r.food)
    expect(foods).toEqual(['flour', '', 'salt'])
  })

  test('a removed row can be put back where it was', async () => {
    const w = mount(IngredientRows, {
      props: { modelValue: [{ food: 'flour' }, { food: 'salt' }, { food: 'sugar' }] },
    })
    await w.findAll('button[aria-label="Remove"]')[1].trigger('click')
    expect(w.emitted('update:modelValue').at(-1)[0].map((r) => r.food)).toEqual(['flour', 'sugar'])

    await w.get('p.undo button').trigger('click')
    expect(w.emitted('update:modelValue').at(-1)[0].map((r) => r.food))
      .toEqual(['flour', 'salt', 'sugar'])
  })

  test('the pasted source line is shown and is dismissible', async () => {
    const w = mount(IngredientRows, {
      props: { modelValue: [{ food: 'flour', sourceText: '- 2 cups flour' }] },
    })
    expect(w.get('.src-txt').text()).toBe('- 2 cups flour')

    await w.get('.src-hide').trigger('click')
    expect(w.find('.src-txt').exists()).toBe(false)
  })
})

describe('IngredientRows undo + reorder safety', () => {
  test('a pending undo is dropped when the parent replaces the whole list', async () => {
    // "Tidy up with AI" and loading a version snapshot both replace the list. A
    // stale Undo there spliced an ingredient from the OLD list into what the
    // user then saved — a silent write of data they never entered.
    const w = mount(IngredientRows, {
      props: { modelValue: [{ food: 'flour' }, { food: 'salt' }] },
    })
    await w.findAll('button[aria-label="Remove"]')[1].trigger('click')
    expect(w.find('p.undo').exists()).toBe(true)

    await w.setProps({ modelValue: [{ food: 'butter' }, { food: 'eggs' }] })

    expect(w.find('p.undo').exists()).toBe(false)
  })

  test('Alt+Down walks a row more than one place', async () => {
    const w = mountIt([{ food: 'a' }, { food: 'b' }, { food: 'c' }])
    await flushPromises()
    const order = () => lastEmit(w).map((r) => r.food)
    const rows = () => w.findAll('.ing-row')

    await rows()[0].trigger('keydown', { key: 'ArrowDown', altKey: true })
    expect(order()).toEqual(['b', 'a', 'c'])
    // Second press must keep moving the SAME row, not undo the first.
    await rows()[1].trigger('keydown', { key: 'ArrowDown', altKey: true })
    expect(order()).toEqual(['b', 'c', 'a'])
  })

  // --- the free-text lane ----------------------------------------------------

  // One constant accessible name; aria-pressed carries the state.
  const TOGGLE = '[aria-label="Write this line as free text"]'
  // Same button; the pressed state is what distinguishes the two directions.
  const UNTOGGLE_STATE = TOGGLE

  test('the free-text toggle collapses the row to a single input', async () => {
    const w = mountIt([{ food: '' }])
    await flushPromises()
    expect(w.find('.ftxt').exists()).toBe(false)

    await w.get(TOGGLE).trigger('click')

    expect(w.findAll('.ftxt')).toHaveLength(1)
    // The qty/unit/food/note grid is gone for this row — that is the point.
    expect(w.find('[aria-label="Quantity"]').exists()).toBe(false)
    expect(w.find('[aria-label="Unit"]').exists()).toBe(false)
    expect(w.find('[aria-label="Note"]').exists()).toBe(false)
  })

  test('an emitted free-text row carries the flag and the line', async () => {
    const w = mountIt([{ food: '' }])
    await flushPromises()
    await w.get(TOGGLE).trigger('click')
    await w.get('.ftxt').setValue('a good knob of butter, for finishing')

    const row = lastEmit(w)[0]
    expect(row.freeText).toBe(true)
    expect(row.display).toBe('a good knob of butter, for finishing')
  })

  test('a row handed in as free text renders in the lane', async () => {
    // The round trip: RecipeDetail maps a stored free-text ingredient to this
    // shape, and the editor must reproduce the lane rather than showing an
    // empty structured row beside a line the author can no longer see.
    const w = mountIt([{ freeText: true, display: 'salt and pepper, to taste' }])
    await flushPromises()

    expect(w.get('.ftxt').element.value).toBe('salt and pepper, to taste')
    expect(w.get(TOGGLE).attributes('aria-pressed')).toBe('true')
  })

  test('toggling into the lane carries the typed text across', async () => {
    // The toggle sits one tab-stop from Remove. Emptying the row the user just
    // typed would be data loss with no undo.
    const w = mountIt([{ quantity: '2', unit: 'tsp', food: 'cinnamon' }])
    await flushPromises()
    await w.get(TOGGLE).trigger('click')

    expect(w.get('.ftxt').element.value).toBe('2 tsp cinnamon')
  })

  test('toggling back out keeps the line in the food field', async () => {
    const w = mountIt([{ freeText: true, display: 'a splash of olive oil' }])
    await flushPromises()
    await w.get(TOGGLE).trigger('click')

    expect(w.get('[aria-label="Ingredient"]').element.value).toBe('a splash of olive oil')
    expect(lastEmit(w)[0].freeText).toBe(false)
  })

  test('an edit made between two toggles is not discarded', async () => {
    // Out of the lane, rewrite the food, back into the lane. Keeping the old
    // `display` "just in case" meant the stale line won and the rewrite
    // vanished — silent data loss with no undo, from two clicks.
    const w = mountIt([{ freeText: true, display: 'a splash of olive oil' }])
    await flushPromises()

    await w.get(UNTOGGLE_STATE).trigger('click')
    await w.get('[aria-label="Ingredient"]').setValue('extra virgin olive oil')
    await w.get(TOGGLE).trigger('click')

    expect(w.get('.ftxt').element.value).toBe('extra virgin olive oil')
  })

  test('entering the lane folds the note into the line and clears it', async () => {
    // The row is one sentence now, and the Note box is gone — an invisible note
    // would keep rendering on the recipe page with no way to edit it.
    const w = mountIt([{ quantity: '2', unit: 'tsp', food: 'cinnamon', note: 'ground' }])
    await flushPromises()
    await w.get(TOGGLE).trigger('click')

    expect(w.get('.ftxt').element.value).toBe('2 tsp cinnamon, ground')
    expect(lastEmit(w)[0].note).toBe('')
  })

  test('structured rows are unaffected by the lane', async () => {
    const w = mountIt([{ quantity: '2', unit: 'cup', food: 'flour', note: 'sifted' }])
    await flushPromises()

    expect(w.find('.ftxt').exists()).toBe(false)
    expect(w.get('[aria-label="Quantity"]').element.value).toBe('2')
    expect(w.get('[aria-label="Note"]').element.value).toBe('sifted')
    // The toggle is off, and merely mounting a structured row emits nothing.
    expect(w.get(TOGGLE).attributes('aria-pressed')).toBe('false')
    expect(w.emitted('update:modelValue')).toBeUndefined()
  })

  test('a component row is not offered the free-text toggle', async () => {
    // It references a recipe, so there is no prose for it to become.
    const w = mountIt([{ quantity: '1', food: 'Garlic Confit',
                         refRecipeId: 'r1', refRecipeName: 'Garlic Confit' }])
    await flushPromises()

    expect(w.find(TOGGLE).exists()).toBe(false)
  })

  test('Ctrl+Alt+Arrow does not reorder', async () => {
    // A desktop workspace shortcut (and used by some screen readers) must not
    // rearrange the user's ingredients as a side effect.
    const w = mountIt([{ food: 'a' }, { food: 'b' }])
    await flushPromises()
    await w.findAll('.ing-row')[1].trigger('keydown', { key: 'ArrowUp', altKey: true, ctrlKey: true })

    expect(w.emitted('update:modelValue')).toBeUndefined()
  })

  // --- linking an EXISTING row (the reported problem) ----------------------

  test('linking an existing row keeps the amount and unit already typed', async () => {
    // The reported case: a line already says "1 unit Roasted Oxtail Stock",
    // and the only way to link it was to delete it and re-add through the
    // picker — which reset the amount to "1 batch" and lost what was written.
    const w = mountIt([{ quantity: '2', unit: 'unit', food: 'Oxtail Stock',
                         note: 'skim it', section: 'For the soup' }])
    await flushPromises()

    await w.get('[aria-label="Link this line to a recipe"]').trigger('click')
    await flushPromises()
    await w.get('.picker-list li').trigger('click')

    const [row] = lastEmit(w)
    expect(row.refRecipeId).toBe('r1')
    expect(row.quantity).toBe('2')          // amount survives
    expect(row.unit).toBe('unit')           // a whole-batch unit survives
    expect(row.note).toBe('skim it')        // and everything else on the row
    expect(row.section).toBe('For the soup')
  })

  test('linking replaces the row rather than appending a second one', async () => {
    const w = mountIt([{ quantity: '1', unit: 'unit', food: 'Oxtail Stock' }])
    await flushPromises()

    await w.get('[aria-label="Link this line to a recipe"]').trigger('click')
    await flushPromises()
    await w.get('.picker-list li').trigger('click')

    expect(lastEmit(w)).toHaveLength(1)
  })

  test('a non-batch unit falls back to batch when the row is linked', async () => {
    // "2 cups" on a component row would expand to TWO WHOLE BATCHES of the
    // sub-recipe in every shopping list, because a component's quantity is a
    // batch multiplier. Keeping the user's "cups" here would invite exactly
    // the mis-scaling the server now guards against.
    const w = mountIt([{ quantity: '2', unit: 'cup', food: 'Oxtail Stock' }])
    await flushPromises()

    await w.get('[aria-label="Link this line to a recipe"]').trigger('click')
    await flushPromises()
    await w.get('.picker-list li').trigger('click')

    const [row] = lastEmit(w)
    expect(row.unit).toBe('batch')
    expect(row.quantity).toBe('2')
  })

  test.each([
    ['1 1/2', '1.5', 1.5], ['1½', '1.5', 1.5], ['1/2', '0.5', 0.5],
    ['a few', '1', 1], ['2-3', '1', 1],
  ])('linking a row whose amount is typed %s saves the amount it shows',
    async (typed, shown, saved) => {
      // "1 1/2" was kept as text: the stepper read it as 1, the line said
      // 1 1/2, and it was saved as 0.
      const w = mountIt([{ quantity: typed, unit: 'batch', food: 'Oxtail Stock' }])
      await flushPromises()

      await w.get('[aria-label="Link this line to a recipe"]').trigger('click')
      await flushPromises()
      await w.get('.picker-list li').trigger('click')

      const [row] = lastEmit(w)
      expect(row.quantity).toBe(shown)
      const payload = rowToPayload(row, 0)
      expect(payload.quantity).toBe(saved)
      expect(payload.display).toBe(`${shown} batch ${row.food}`)
    })

  test('a blank amount becomes one rather than zero', async () => {
    const w = mountIt([{ quantity: '', unit: '', food: 'Oxtail Stock' }])
    await flushPromises()

    await w.get('[aria-label="Link this line to a recipe"]').trigger('click')
    await flushPromises()
    await w.get('.picker-list li').trigger('click')

    expect(lastEmit(w)[0].quantity).toBe('1')
  })

  const link = async (w) => {
    await w.get('[aria-label="Link this line to a recipe"]').trigger('click')
    await flushPromises()
    await w.get('.picker-list li').trigger('click')
  }

  test.each([
    ['prose', { display: 'a good ladle of stock', freeText: true }],
    ['a line kept as written', { display: 'a good ladle of stock', food: null }],
  ])('linking %s keeps what it said as the note', async (_, ing) => {
    const w = mountIt([ingredientToRow(ing)])
    await flushPromises()
    await link(w)

    const payload = rowToPayload(lastEmit(w)[0], 0)
    expect(payload).toMatchObject({ refRecipeId: 'r1', freeText: false, note: 'a good ladle of stock',
                                    display: '1 batch Garlic Confit, a good ladle of stock' })
  })

  test('linking a loaded line keeps the words that are not its food', async () => {
    const w = mountIt([ingredientToRow({ display: '3 cups good stock, strained', quantity: 3, unit: 'cup', food: 'stock' })])
    await flushPromises()
    await link(w)

    expect(rowToPayload(lastEmit(w)[0], 0).display).toBe('3 batch good Garlic Confit, strained')
  })

  test('removing, undoing and moving a row leave its line alone', async () => {
    const line = '2 dozen eggs, beaten'
    const w = mountIt([ingredientToRow({ display: line, quantity: 2, food: 'egg' }),
                       ingredientToRow({ display: 'eggs, three', quantity: 0, food: null })])
    await flushPromises()
    for (const i of [0, 1]) {
      await w.findAll('[aria-label="Remove"]')[i].trigger('click')
      await w.get('.undo button').trigger('click')
    }
    await w.findAll('[aria-label="Move down"]')[0].trigger('click')

    expect(lastEmit(w).map((r) => rowToPayload(r, 0).display)).toEqual(['eggs, three', line])
  })

  test('the free-text lane takes a loaded line whole, and a note it does not say', async () => {
    const w = mountIt([ingredientToRow({ display: '2 dozen eggs, beaten', quantity: 2, food: 'egg', note: 'cold' })])
    await flushPromises()
    await w.get(TOGGLE).trigger('click')
    expect(w.get('.ftxt').element.value).toBe('2 dozen eggs, beaten, cold')
    await w.get(TOGGLE).trigger('click')
    // One field holds all of it: no amount is left in another to say it twice.
    expect(rowToPayload(lastEmit(w)[0], 0).display).toBe('2 dozen eggs, beaten, cold')
  })

  test('unlinking keeps the line as plain text instead of emptying it', async () => {
    const w = mountIt([{ quantity: '1', unit: 'batch', food: 'Garlic Confit',
                         refRecipeId: 'r1', refRecipeName: 'Garlic Confit' }])
    await flushPromises()

    await w.get('[aria-label="Unlink this recipe"]').trigger('click')

    const [row] = lastEmit(w)
    expect(row.refRecipeId).toBe('')
    expect(row.food).toBe('Garlic Confit')   // the line still says what it was
  })

  test('the component row shows its own unit, not a hardcoded batch', async () => {
    const w = mountIt([{ quantity: '1', unit: 'unit', food: 'Oxtail Stock',
                         refRecipeId: 'r1', refRecipeName: 'Oxtail Stock' }])
    await flushPromises()

    expect(w.get('.bunit').text()).toBe('unit')
    // And the stepper's accessible name follows the unit.
    expect(w.find('[aria-label="More units"]').exists()).toBe(true)
  })

  // --- the suggestion, which is what makes any of it discoverable ----------

  test('a line naming one of your recipes offers to link it', async () => {
    const w = mountIt([{ quantity: '1', unit: '', food: 'Garlic Confit' }])
    await flushPromises()

    const hint = w.find('.link-hint')
    expect(hint.exists()).toBe(true)
    expect(hint.text()).toContain('Garlic Confit')
  })

  test('accepting the suggestion links the row in place', async () => {
    const w = mountIt([{ quantity: '3', unit: 'unit', food: 'Garlic Confit' }])
    await flushPromises()

    await w.get('.lh-act').trigger('click')

    const [row] = lastEmit(w)
    expect(row.refRecipeId).toBe('r1')
    expect(row.quantity).toBe('3')
  })

  test('a dismissed suggestion does not come back', async () => {
    // Being told twice about a decision you already made is nagging, and the
    // row's own link button is still there if the user changes their mind.
    const w = mountIt([{ quantity: '1', unit: '', food: 'Garlic Confit' }])
    await flushPromises()

    await w.get('.lh-dis').trigger('click')   // reads "No thanks", not a ✕
    await flushPromises()

    expect(w.find('.link-hint').exists()).toBe(false)
  })

  test('no suggestion is shown on a row that is already linked', async () => {
    const w = mountIt([{ quantity: '1', unit: 'batch', food: 'Garlic Confit',
                         refRecipeId: 'r1', refRecipeName: 'Garlic Confit' }])
    await flushPromises()

    expect(w.find('.link-hint').exists()).toBe(false)
  })
})
