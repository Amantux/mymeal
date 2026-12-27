/**
 * Filtering the recipe list by what a recipe contains.
 *
 * The backend reports four states and refuses to return a boolean, so the
 * POLICY lives here — and a policy about allergens is the kind that is easy to
 * make quietly wrong. These tests pin the two halves that matter:
 *
 *   contains / mayContain  -> removed
 *   unknown                -> KEPT, and marked
 *
 * Dropping `unknown` silently is a false clearance in reverse: the cook never
 * learns the one recipe that might have had it was hidden. Keeping it unmarked
 * presents an unverified recipe as cleared. Both are regressions this file
 * should catch.
 */
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { beforeEach, describe, expect, test, vi } from 'vitest'

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))

const get = vi.fn()
vi.mock('../../api', () => ({
  api: { get: (...a) => get(...a) },
  mediaUrl: (p) => p,
}))

import Recipes from '../Recipes.vue'
import { useUI } from '../../stores/ui'

const LIST = {
  items: [
    { id: 'milky', name: 'Milky Thing', tags: [], categories: [] },
    { id: 'maybe', name: 'Maybe Nuts', tags: [], categories: [] },
    { id: 'dunno', name: 'Unreadable One', tags: [], categories: [] },
    { id: 'clean', name: 'Plain Rice', tags: [], categories: [] },
  ],
}

const TAGS = {
  truncated: false,
  failed: [],
  allergens: ['Milk', 'Tree nuts'],
  diets: ['Vegan'],
  recipes: {
    milky: { status: 'screened', contains: ['Milk'], mayContain: [], unknown: [],
             incompatibleDiets: ['Vegan'], compatibleDiets: [], uncertainDiets: [],
             unreadable: 0, fullyScreened: true },
    maybe: { status: 'screened', contains: [], mayContain: ['Tree nuts'], unknown: [],
             incompatibleDiets: [], compatibleDiets: ['Vegan'], uncertainDiets: [],
             unreadable: 0, fullyScreened: true },
    dunno: { status: 'screened', contains: [], mayContain: [], unknown: ['Milk'],
             incompatibleDiets: [], compatibleDiets: [], uncertainDiets: ['Vegan'],
             unreadable: 2, fullyScreened: false },
    clean: { status: 'screened', contains: [], mayContain: [], unknown: [],
             incompatibleDiets: [], compatibleDiets: ['Vegan'], uncertainDiets: [],
             unreadable: 0, fullyScreened: true },
  },
}

beforeEach(() => {
  get.mockReset()
  get.mockImplementation((path) => {
    const p = String(path || '')
    if (p.startsWith('/recipes/safety-tags')) return Promise.resolve(TAGS)
    if (p.startsWith('/recipes')) return Promise.resolve(LIST)
    if (p === '/categories') return Promise.resolve([])
    return Promise.resolve([])
  })
})

async function mounted() {
  // useLoader reaches a Pinia store, same as the detail view's spec.
  const w = mount(Recipes, { global: { plugins: [createPinia()] } })
  await flushPromises()
  return w
}

const titles = (w) => w.findAll('.title').map((t) => t.text())

describe('Recipes — allergens & diets filter', () => {
  test('the screening is not fetched until the filter is opened', async () => {
    await mounted()

    // ~15 ms a recipe server-side. Every visitor would pay it for a control
    // most never open.
    expect(get.mock.calls.some(([p]) => String(p).includes('safety-tags'))).toBe(false)
  })

  test('opening the filter fetches it once', async () => {
    const w = await mounted()

    await w.get('.sf-filter').trigger('toggle')
    await flushPromises()
    await w.get('.sf-filter').trigger('toggle')
    await flushPromises()

    const calls = get.mock.calls.filter(([p]) => String(p).includes('safety-tags'))
    expect(calls).toHaveLength(1)
  })

  test('says it is checking, and asks again while the server is busy', async () => {
    vi.useFakeTimers()
    try {
      let busy = 2
      get.mockImplementation(async (path) => {
        if (String(path).startsWith('/recipes/safety-tags')) {
          return busy-- > 0 ? { status: 'checking' } : TAGS
        }
        return String(path).startsWith('/recipes') ? LIST : []
      })
      const w = await mounted()
      await w.get('.sf-filter').trigger('toggle')
      await flushPromises()

      expect(w.get('.sf-filter').text()).toContain('Checking your recipes')
      expect(w.findAll('.sf-opt')).toHaveLength(0)

      await vi.advanceTimersByTimeAsync(3000)

      expect(w.get('.sf-filter').text()).not.toContain('Checking your recipes')
      expect(w.findAll('.sf-opt')).toHaveLength(2)
    } finally {
      vi.useRealTimers()
    }
  })

  test('stops asking when the page is left', async () => {
    vi.useFakeTimers()
    try {
      get.mockImplementation(async (path) => (
        String(path).startsWith('/recipes/safety-tags') ? { status: 'checking' }
          : String(path).startsWith('/recipes') ? LIST : []))
      const w = await mounted()
      await w.get('.sf-filter').trigger('toggle')
      await flushPromises()
      w.unmount()
      const before = get.mock.calls.length
      await vi.advanceTimersByTimeAsync(10000)

      expect(get.mock.calls.length).toBe(before)
    } finally {
      vi.useRealTimers()
    }
  })

  test('a recipe changed elsewhere gets its new answer', async () => {
    const w = await withAvoid('Milk')
    expect(titles(w)).toContain('Plain Rice')
    get.mockImplementation(async (path) => (
      String(path).startsWith('/recipes/safety-tags')
        ? { ...TAGS, recipes: { ...TAGS.recipes, clean: TAGS.recipes.milky } }
        : String(path).startsWith('/recipes') ? LIST : []))
    useUI().dataChanged()
    await flushPromises()

    expect(titles(w)).not.toContain('Plain Rice')
  })

  test('the options offered come from the screening, not a hardcoded list', async () => {
    const w = await mounted()
    await w.get('.sf-filter').trigger('toggle')
    await flushPromises()

    const labels = w.findAll('.sf-opt').map((o) => o.text())
    expect(labels).toEqual(['Milk', 'Tree nuts'])
  })

  async function withAvoid(allergen) {
    const w = await mounted()
    await w.get('.sf-filter').trigger('toggle')
    await flushPromises()
    const box = w.findAll('.sf-opt input')
      .find((_, i) => w.findAll('.sf-opt')[i].text() === allergen)
    await box.setValue(true)
    await flushPromises()
    return w
  }

  // What each request is answered with, in turn; the last one from then on.
  function answers({ tags, list = [LIST] }) {
    const next = (all) => (all.length > 1 ? all.shift() : all[0])
    get.mockImplementation(async (path) => {
      const p = String(path)
      const got = p.startsWith('/recipes/safety-tags') ? next(tags)
        : p.startsWith('/recipes') ? next(list) : []
      if (got instanceof Error) throw got
      return got
    })
  }
  const notice = (w) => {
    const found = w.find('.sf-old')
    return found.exists() ? found.text() : ''
  }
  const reason = (w, name) => {
    const card = w.findAll('.item-card').find((c) => c.get('.title').text() === name)
    const why = card.find('.sf-unsure')
    return why.exists() ? why.text() : ''
  }
  const later = (id, at, more = {}) => ({
    items: LIST.items.map((r) => ({
      ...r, updatedAt: r.id === id ? at : '2026-01-01T10:00:00', ...more[r.id],
    })),
  })
  const dated = (more = {}) => ({
    ...TAGS,
    recipes: Object.fromEntries(Object.entries(TAGS.recipes).map(([id, t]) => [
      id, { ...t, updatedAt: '2026-01-01T10:00:00', ...more[id] }])),
  })

  test.each([
    ['a 500', Object.assign(new Error('Server error'), { status: 500 })],
    ['a dropped connection', new TypeError('Failed to fetch')],
  ])('%s keeps the filter on and says the answers may be old', async (_, wrong) => {
    const w = await withAvoid('Milk')
    answers({ tags: [wrong] })
    useUI().dataChanged()
    await flushPromises()

    expect(titles(w)).toEqual(['Maybe Nuts', 'Unreadable One', 'Plain Rice'])
    expect(notice(w)).toContain('may be out of date')
    expect(w.get('.sf-filter').text()).not.toContain('out of date') // it may be closed
    expect(w.findAll('.sf-opt input')[0].element.checked).toBe(true)

    answers({ tags: [{ ...TAGS, recipes: { ...TAGS.recipes, clean: TAGS.recipes.milky } }] })
    await w.get('.sf-old button').trigger('click')
    await flushPromises()

    expect(notice(w)).toBe('')
    expect(titles(w)).toEqual(['Maybe Nuts', 'Unreadable One'])
  })

  test('one failure is tried again, and nothing is said about it', async () => {
    const w = await withAvoid('Milk')
    answers({ tags: [
      new Error('Server error'),
      { ...TAGS, recipes: { ...TAGS.recipes, clean: TAGS.recipes.milky } }] })
    useUI().dataChanged()
    await flushPromises()

    expect(notice(w)).toBe('')
    expect(titles(w)).toEqual(['Maybe Nuts', 'Unreadable One'])
  })

  test('says so while it checks again, and keeps the filter on', async () => {
    const w = await withAvoid('Milk')
    let answer
    get.mockImplementation((path) => (
      String(path).startsWith('/recipes/safety-tags')
        ? new Promise((done) => { answer = done }) : Promise.resolve(LIST)))
    useUI().dataChanged()
    await flushPromises()

    expect(notice(w)).toContain('being checked again')
    expect(titles(w)).not.toContain('Milky Thing')

    answer(TAGS)
    await flushPromises()
    expect(notice(w)).toBe('')
  })

  test('says nothing above the list while no filter is on', async () => {
    const w = await mounted()
    await w.get('.sf-filter').trigger('toggle')
    await flushPromises()
    get.mockImplementation(() => new Promise(() => {}))
    useUI().dataChanged()
    await flushPromises()

    expect(notice(w)).toBe('')
  })

  test('new and changed recipes are not checked, and say so', async () => {
    answers({ tags: [dated(), new Error('x')], list: [
      later(), {
        items: [...later('clean', '2026-01-01T10:00:00.5').items,
          { id: 'new', name: 'Butter Cake', tags: [], categories: [],
            updatedAt: '2026-01-02T10:00:00' }],
      }] })
    const w = await withAvoid('Tree nuts')
    expect(reason(w, 'Plain Rice')).toBe('')
    useUI().dataChanged()
    await flushPromises()

    expect(notice(w)).toContain('out of date')
    expect(reason(w, 'Butter Cake')).toContain('not checked')
    expect(reason(w, 'Plain Rice')).toContain('not checked')
    expect(reason(w, 'Milky Thing')).toBe('') // did not change
    expect(titles(w)).not.toContain('Maybe Nuts')
  })

  test('a recipe that uses another is not checked while the answers are old', async () => {
    answers({ tags: [dated({ clean: { restsOnOthers: true } }), new Error('x')] })
    const w = await withAvoid('Milk')
    expect(reason(w, 'Plain Rice')).toBe('')
    useUI().dataChanged()
    await flushPromises()

    expect(reason(w, 'Plain Rice')).toContain('not checked')
    expect(reason(w, 'Maybe Nuts')).toBe('')
  })

  test('...nor while they are being replaced', async () => {
    answers({ tags: [dated({ clean: { restsOnOthers: true } })] })
    const w = await withAvoid('Milk')
    get.mockImplementation(() => new Promise(() => {}))
    useUI().dataChanged()
    await flushPromises()

    expect(reason(w, 'Plain Rice')).toContain('not checked')
  })

  test('a failure that comes after the new answer is not reported', async () => {
    const w = await withAvoid('Milk')
    const pending = []
    get.mockImplementation((path) => (
      String(path).startsWith('/recipes/safety-tags')
        ? new Promise((done, fail) => { pending.push({ done, fail }) })
        : Promise.resolve(LIST)))
    // Two tries of the first question fail, the last after the second's answer.
    useUI().dataChanged()
    await flushPromises()
    useUI().dataChanged()
    await flushPromises()
    pending[1].done(TAGS)
    await flushPromises()
    pending[0].fail(new Error('Server error'))
    await flushPromises()

    expect(pending).toHaveLength(2)
    expect(notice(w)).toBe('')
  })

  test('a change asks again after a first request that failed', async () => {
    answers({ tags: [new Error('Server error'), TAGS] })
    const w = await mounted()
    await w.get('.sf-filter').trigger('toggle')
    await flushPromises()
    useUI().dataChanged()
    await flushPromises()

    expect(notice(w)).toBe('')
    expect(w.findAll('.sf-opt')).toHaveLength(2)
  })

  test('a recipe the server could not check says so', async () => {
    const { clean: _, ...rest } = TAGS.recipes
    answers({ tags: [{ ...TAGS, recipes: rest, failed: ['clean'] }] })
    const w = await withAvoid('Milk')

    expect(reason(w, 'Plain Rice')).toContain('not checked')
  })

  test('when the very first request fails, the list says it is not filtered', async () => {
    answers({ tags: [new Error('Server error'), TAGS] })
    const w = await mounted()
    await w.get('.sf-filter').trigger('toggle')
    await flushPromises()

    expect(notice(w)).toContain('could not be checked')
    expect(notice(w)).toContain('not filtered')
    expect(w.findAll('.sf-opt')).toHaveLength(0)

    await w.get('.sf-old button').trigger('click')
    await flushPromises()
    expect(notice(w)).toBe('')
    expect(w.findAll('.sf-opt')).toHaveLength(2)
  })

  test.each([['the first answer', false], ['a later one', true]])(
    'an answer to a question from before a change is not used: %s', async (_, open) => {
      const w = open ? await withAvoid('Milk') : await mounted()
      const pending = []
      get.mockImplementation((path) => (
        String(path).startsWith('/recipes/safety-tags')
          ? new Promise((done) => { pending.push(done) })
          : Promise.resolve(LIST)))
      if (open) useUI().dataChanged()
      else await w.get('.sf-filter').trigger('toggle')
      await flushPromises()
      useUI().dataChanged()
      await flushPromises()
      expect(pending).toHaveLength(2)

      // The new answer first, then the old one: another worker was slower.
      pending[1]({ ...TAGS, allergens: ['Milk', 'Egg'],
        recipes: { ...TAGS.recipes, clean: TAGS.recipes.milky } })
      await flushPromises()
      pending[0]({ ...TAGS, allergens: ['Old'] })
      await flushPromises()

      expect(w.findAll('.sf-opt').map((o) => o.text())).toEqual(['Egg', 'Milk'])
      if (open) expect(titles(w)).not.toContain('Plain Rice')
    })

  test('an old answer that comes first is not used either', async () => {
    const w = await withAvoid('Milk')
    const pending = []
    get.mockImplementation((path) => (
      String(path).startsWith('/recipes/safety-tags')
        ? new Promise((done) => { pending.push(done) }) : Promise.resolve(LIST)))
    useUI().dataChanged()
    await flushPromises()
    pending[0]({ ...TAGS, allergens: ['Old'] }) // on its way when the next change comes
    useUI().dataChanged()
    await flushPromises()

    expect(w.findAll('.sf-opt').map((o) => o.text())).not.toContain('Old')
    expect(notice(w)).toContain('being checked again')
  })

  test('a diet that was chosen stays chosen', async () => {
    const w = await withAvoid('Milk')
    await w.get('.sf-diet select').setValue('Vegan')
    answers({ tags: [{ ...TAGS, diets: [] }] })
    useUI().dataChanged()
    await flushPromises()

    expect(w.get('.sf-diet select').element.value).toBe('Vegan')
  })

  test('what was chosen can be switched off when no recipe has it any more', async () => {
    const w = await withAvoid('Milk')
    answers({ tags: [{ ...TAGS, allergens: [], diets: [] }] })
    useUI().dataChanged()
    await flushPromises()

    expect(w.findAll('.sf-opt').map((o) => o.text())).toEqual(['Milk'])
    await w.get('.sf-filter .secondary').trigger('click')
    expect(titles(w)).toHaveLength(4)
  })

  test('a CONTAINS match is removed', async () => {
    const w = await withAvoid('Milk')

    expect(titles(w)).not.toContain('Milky Thing')
  })

  test('a MAY CONTAIN match is removed too', async () => {
    // "May contain" is the state a cook with an allergy acts on exactly like
    // "contains". Treating it as a soft signal would be the dangerous reading.
    const w = await withAvoid('Tree nuts')

    expect(titles(w)).not.toContain('Maybe Nuts')
  })

  test('an UNKNOWN is kept and marked, never silently dropped', async () => {
    const w = await withAvoid('Milk')

    // Kept: hiding it would mean the cook never learns the one recipe that
    // might have contained milk was removed on a guess.
    expect(titles(w)).toContain('Unreadable One')
    // Marked: and the marker NAMES the allergen, so the reader does not have
    // to open the recipe to find out what was unverified.
    const warn = w.findAll('.sf-unsure').map((n) => n.text()).join(' ')
    expect(warn).toContain('could not tell')
    expect(warn).toContain('Milk')
  })

  test('a recipe with nothing flagged is kept and not marked', async () => {
    const w = await withAvoid('Milk')

    expect(titles(w)).toContain('Plain Rice')
    expect(w.findAll('.sf-unsure').map((n) => n.text()).join(' '))
      .not.toContain('Plain Rice')
  })

  test('requiring a diet removes a declared conflict only', async () => {
    const w = await mounted()
    await w.get('.sf-filter').trigger('toggle')
    await flushPromises()

    await w.get('.sf-diet select').setValue('Vegan')
    await flushPromises()

    expect(titles(w)).not.toContain('Milky Thing')   // incompatible
    expect(titles(w)).toContain('Plain Rice')        // compatible
    // Uncertain is surfaced, not filtered — same reasoning as `unknown`.
    expect(titles(w)).toContain('Unreadable One')
  })

  test('the filter states its limits where the filtering happens', async () => {
    const w = await mounted()
    await w.get('.sf-filter').trigger('toggle')
    await flushPromises()

    const caveat = w.findAll('.sf-caveat').map((p) => p.text()).join(' ').toLowerCase()
    // A cook using this as an allergy filter needs the limits BEFORE they
    // trust the result; "always read the packaging" on the recipe page
    // afterwards is too late.
    expect(caveat).toContain('not a safety check')
    expect(caveat).toContain('ingredient text')
    // And it must not claim what it cannot.
    for (const banned of ['free from', 'guarantee', 'certified', 'safe for']) {
      expect(caveat).not.toContain(banned)
    }
  })

  test('filtering everything out explains why, and offers a way back', async () => {
    // Its own fixture: in the shared one, avoiding both allergens still leaves
    // the `unknown` recipe and the clean one — which is the policy working, not
    // an empty list. To reach the empty state every recipe must actually be
    // excluded.
    get.mockImplementation((path) => {
      const p = String(path || '')
      if (p.startsWith('/recipes/safety-tags')) {
        return Promise.resolve({
          truncated: false, failed: [], allergens: ['Milk'], diets: [],
          recipes: Object.fromEntries(LIST.items.map((r) => [r.id, {
            status: 'screened', contains: ['Milk'], mayContain: [], unknown: [],
            incompatibleDiets: [], compatibleDiets: [], uncertainDiets: [],
            unreadable: 0, fullyScreened: true,
          }])),
        })
      }
      if (p.startsWith('/recipes')) return Promise.resolve(LIST)
      if (p === '/categories') return Promise.resolve([])
      return Promise.resolve([])
    })

    const w = await mounted()
    await w.get('.sf-filter').trigger('toggle')
    await flushPromises()
    await w.get('.sf-opt input').setValue(true)
    await flushPromises()

    const text = w.text()
    expect(text).toContain('No matches')
    // Says WHY it is empty — "No matches" alone reads as "you have no
    // recipes", which would be alarming and wrong.
    expect(text.toLowerCase()).toContain('asked to avoid')
    // And a way back out, on the empty state itself.
    expect(text.toLowerCase()).toContain('clear allergen filters')
  })
})
