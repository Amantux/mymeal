/**
 * The serving controls in the Ingredients toolbar: the 1x/2x/4x presets and
 * the typed servings field, beside the −/+ stepper.
 *
 * The invariants under test, each written so a plausible regression breaks it:
 *
 *   - ONE commit path: presets, stepper and field all route through the single
 *     function that writes viewServings, so every control stays in sync with
 *     the others and with the field's mirrored text.
 *   - The multiplier is derived, never stored: a count matching no preset
 *     (a typed 3 on a base-2 recipe) leaves every preset unpressed rather
 *     than snapping to the nearest.
 *   - Fetch discipline: keystrokes and double-clicks fire zero ?servings=
 *     requests; a commit fires at most the one existing scale fetch, and
 *     returning to the base count fires none (the refreshView guard).
 *   - Validation: only an integer >= 1 commits; '1.5', 'abc', '', '0', '-1'
 *     and '1e5' revert the field and touch no state.
 *   - Keyboard: the preset group is ONE tab stop (roving tabindex); arrows
 *     move focus without committing; Enter commits, Escape reverts and keeps
 *     focus.
 *   - The base-amount hint: a scaled row whose id matches a base ingredient
 *     shows the base `display` line verbatim ("· was 200 ml milk"); rows the
 *     backend left unscaled and rows with no base counterpart show nothing,
 *     and the unscaled view shows nothing at all. The words carry the
 *     difference, never colour alone.
 *   - Persistence: the last COMMITTED integer is the only thing ever written
 *     (invalid entries never reach storage), a stored count is restored on
 *     open before the initial refresh (zero extra fetches), clamped to >= 1,
 *     and the URL's ?servings= wins over the stored value.
 */
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest'

// The route the component sees. `query` is mutable so the URL-wins tests can
// set ?servings= without re-mocking the module — vi.mock factories are
// hoisted above the imports, so they can only close over vi.hoisted state.
const routeState = vi.hoisted(() => ({ query: {} }))
vi.mock('vue-router', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useRoute: () => ({ path: '/recipes/r1', params: { id: 'r1' }, query: routeState.query }),
  onBeforeRouteLeave: () => {},
}))

const get = vi.fn()
vi.mock('../../api', () => ({
  api: {
    get: (...a) => get(...a),
    post: vi.fn().mockResolvedValue({}),
    put: vi.fn().mockResolvedValue({}),
    del: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    upload: vi.fn(),
    uploadPost: vi.fn(),
  },
  apiUrl: (p) => p,
  mediaUrl: (p) => p,
  streamPost: vi.fn(),
}))

import RecipeDetail from '../RecipeDetail.vue'

// Unmount every mount after its test. RecipeDetail's form fields are v-model
// inputs; a live instance whose pending refresh resolves after the file's
// environment is torn down patches DOM against missing globals, which surfaces
// as an unhandled rejection that fails the run even when every assertion
// passed. (Same teardown race that made IngredientRows.spec.js flaky.)
const mounted = []
afterEach(() => {
  while (mounted.length) mounted.pop().unmount()
})

// One ingredient so the Ingredients toolbar (and its servings block) renders;
// base servings 2, so 1x/2x/4x mean 2/4/8 and a typed 3 matches no preset.
const ING = {
  id: 'i1', display: '200 ml milk', restText: '200 ml milk',
  quantity: 200, unit: { name: 'ml' },
}
const RECIPE = {
  id: 'r1', slug: 'r1', name: 'Test Recipe', servings: 2, ingredients: [ING],
  steps: [], tags: [], categories: [], videos: [], nutrition: null,
}

function serve() {
  get.mockImplementation((raw) => {
    const path = String(raw || '')
    if (path.endsWith('/safety')) return Promise.resolve({ status: 'no_ingredients', screenedLines: 0 })
    if (path.includes('/versions')) return Promise.resolve({ items: [] })
    if (path === '/categories') return Promise.resolve([])
    return Promise.resolve(RECIPE)
  })
}

// Only the ?servings= scale fetches count. The mount-time recipe, safety,
// versions and categories calls are not scale requests and must never be.
const scaleUrls = () => get.mock.calls.filter(([p]) => String(p).includes('servings=')).map(([p]) => String(p))

async function mountRecipe(withServe = serve) {
  withServe()
  const w = mount(RecipeDetail, { global: { plugins: [createPinia()] }, attachTo: document.body })
  mounted.push(w)
  await flushPromises()
  await flushPromises()
  return w
}

const presetBtns = (w) => w.findAll('.scale-presets button')
const preset = (w, label) => presetBtns(w).find((b) => b.text() === label)
const field = (w) => w.get('.servings-field input')
const pressed = (w, label) => preset(w, label).attributes('aria-pressed')
const moreBtn = (w) => w.get('[aria-label="More servings"]')
const fewerBtn = (w) => w.get('[aria-label="Fewer servings"]')

beforeEach(() => {
  get.mockReset()
  // Commits now persist (that is the feature under test), so a count stored
  // by one test would restore into the next and masquerade as a base view.
  // Every test starts with an empty store and a clean URL.
  localStorage.clear()
  routeState.query = {}
})

describe('the 1x/2x/4x preset group', () => {
  test('renders one button per preset, each announcing its effective amount', async () => {
    const w = await mountRecipe()
    const group = w.get('[role="group"][aria-label="Scale presets"]')
    expect(group.findAll('button').map((b) => b.text())).toEqual(['1x', '2x', '4x'])
    expect(preset(w, '1x').attributes('aria-label')).toBe('1x, 2 servings')
    expect(preset(w, '2x').attributes('aria-label')).toBe('2x, 4 servings')
    expect(preset(w, '4x').attributes('aria-label')).toBe('4x, 8 servings')
  })

  test('the base view starts with 1x pressed and nothing scaled yet', async () => {
    const w = await mountRecipe()
    expect(pressed(w, '1x')).toBe('true')
    expect(pressed(w, '2x')).toBe('false')
    expect(pressed(w, '4x')).toBe('false')
    expect(field(w).element.value).toBe('2')
    expect(scaleUrls()).toEqual([])
  })

  test('2x commits base×2 with exactly one ?servings= fetch and highlights only 2x', async () => {
    const w = await mountRecipe()
    await preset(w, '2x').trigger('click')
    await flushPromises()
    expect(w.vm.viewServings).toBe(4)
    expect(field(w).element.value).toBe('4')
    expect(scaleUrls()).toEqual(['/recipes/r1?servings=4'])
    expect(pressed(w, '2x')).toBe('true')
    expect(preset(w, '2x').classes()).toContain('active')
    expect(pressed(w, '1x')).toBe('false')
    expect(pressed(w, '4x')).toBe('false')
  })

  test('4x fetches once; returning to base through 1x fetches nothing more', async () => {
    const w = await mountRecipe()
    await preset(w, '4x').trigger('click')
    await flushPromises()
    expect(scaleUrls()).toEqual(['/recipes/r1?servings=8'])
    await preset(w, '1x').trigger('click')
    await flushPromises()
    expect(w.vm.viewServings).toBe(2)
    // The existing refreshView guard: the base view needs no request.
    expect(scaleUrls()).toEqual(['/recipes/r1?servings=8'])
    expect(pressed(w, '1x')).toBe('true')
    expect(field(w).element.value).toBe('2')
  })

  test('a typed count matching no preset leaves every preset unpressed', async () => {
    const w = await mountRecipe()
    await field(w).setValue('3')
    await field(w).trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(w.vm.viewServings).toBe(3)
    expect(scaleUrls()).toEqual(['/recipes/r1?servings=3'])
    expect(pressed(w, '1x')).toBe('false')
    expect(pressed(w, '2x')).toBe('false')
    expect(pressed(w, '4x')).toBe('false')
    expect(presetBtns(w).filter((b) => b.classes().includes('active'))).toHaveLength(0)
  })

  test('the group is one tab stop: exactly one button is tabbable, following the active preset', async () => {
    const w = await mountRecipe()
    expect(presetBtns(w).map((b) => b.attributes('tabindex'))).toEqual(['0', '-1', '-1'])
    await preset(w, '4x').trigger('click')
    await flushPromises()
    expect(presetBtns(w).map((b) => b.attributes('tabindex'))).toEqual(['-1', '-1', '0'])
  })

  test('arrow keys move focus within the group without committing', async () => {
    const w = await mountRecipe()
    const btns = presetBtns(w)
    btns[0].element.focus()
    await btns[0].trigger('keydown', { key: 'ArrowRight' })
    expect(document.activeElement).toBe(btns[1].element)
    await btns[1].trigger('keydown', { key: 'ArrowRight' })
    expect(document.activeElement).toBe(btns[2].element)
    await btns[2].trigger('keydown', { key: 'ArrowLeft' })
    expect(document.activeElement).toBe(btns[1].element)
    // Wraps at the ends rather than escaping the group.
    await btns[1].trigger('keydown', { key: 'ArrowLeft' })
    await btns[0].trigger('keydown', { key: 'ArrowLeft' })
    expect(document.activeElement).toBe(btns[2].element)
    await btns[2].trigger('keydown', { key: 'Home' })
    expect(document.activeElement).toBe(btns[0].element)
    // Focus moved; nothing was committed and nothing was fetched.
    expect(w.vm.viewServings).toBe(2)
    expect(scaleUrls()).toEqual([])
  })
})

describe('the stepper stays in sync through the same commit path', () => {
  test('＋ commits through the shared function: field, viewServings and fetch all follow', async () => {
    const w = await mountRecipe()
    await moreBtn(w).trigger('click')
    await flushPromises()
    expect(w.vm.viewServings).toBe(3)
    expect(field(w).element.value).toBe('3')
    expect(scaleUrls()).toEqual(['/recipes/r1?servings=3'])
    // 3 is not a preset multiple of the base-2 recipe: nothing is highlighted.
    expect(pressed(w, '1x')).toBe('false')
    expect(pressed(w, '2x')).toBe('false')
    // Down to base: 1x is pressed again and the guard skips the fetch.
    await fewerBtn(w).trigger('click')
    await flushPromises()
    expect(w.vm.viewServings).toBe(2)
    expect(pressed(w, '1x')).toBe('true')
    expect(scaleUrls()).toEqual(['/recipes/r1?servings=3'])
  })

  test('− clamps at 1 instead of going below', async () => {
    const w = await mountRecipe()
    await fewerBtn(w).trigger('click')
    await flushPromises()
    expect(w.vm.viewServings).toBe(1)
    expect(field(w).element.value).toBe('1')
    await fewerBtn(w).trigger('click')
    await flushPromises()
    expect(w.vm.viewServings).toBe(1)
    expect(field(w).element.value).toBe('1')
    expect(scaleUrls()).toEqual(['/recipes/r1?servings=1'])
  })
})

describe('the typed field validates before it commits', () => {
  test.each(['1.5', 'abc', '', '-1', '0', '1e5'])(
    'blur on %j reverts to the last committed count with no fetch',
    async (bad) => {
      const w = await mountRecipe()
      await field(w).setValue(bad)
      await field(w).trigger('blur')
      await flushPromises()
      expect(w.vm.viewServings).toBe(2)
      expect(field(w).element.value).toBe('2')
      expect(scaleUrls()).toEqual([])
    })

  test('a valid integer commits on Enter, keeps focus, and fetches once', async () => {
    const w = await mountRecipe()
    const input = field(w)
    input.element.focus()
    await input.setValue('3')
    await input.trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(w.vm.viewServings).toBe(3)
    expect(field(w).element.value).toBe('3')
    expect(scaleUrls()).toEqual(['/recipes/r1?servings=3'])
    expect(document.activeElement).toBe(input.element)
  })

  test('keystrokes alone fire no requests', async () => {
    const w = await mountRecipe()
    await field(w).setValue('7')
    await flushPromises()
    expect(w.vm.viewServings).toBe(2)
    expect(field(w).element.value).toBe('7') // the draft is held, not committed
    expect(scaleUrls()).toEqual([])
  })

  test('Escape reverts the draft and keeps focus; a later blur commits nothing new', async () => {
    const w = await mountRecipe()
    const input = field(w)
    input.element.focus()
    await input.setValue('9')
    await input.trigger('keydown', { key: 'Escape' })
    await flushPromises()
    expect(field(w).element.value).toBe('2')
    expect(document.activeElement).toBe(input.element)
    expect(scaleUrls()).toEqual([])
    await input.trigger('blur')
    await flushPromises()
    expect(w.vm.viewServings).toBe(2)
    expect(scaleUrls()).toEqual([])
  })

  test('double-click selects the value, fetches nothing, and filters digits for the session', async () => {
    const w = await mountRecipe()
    const input = field(w)
    await input.trigger('dblclick')
    expect(input.element.selectionStart).toBe(0)
    expect(input.element.selectionEnd).toBe(1)
    expect(scaleUrls()).toEqual([])
    // Select-then-type is a replacement: '1a2' must not survive in the box.
    await input.setValue('1a2')
    expect(field(w).element.value).toBe('12')
    expect(scaleUrls()).toEqual([])
    await input.trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(w.vm.viewServings).toBe(12)
    expect(scaleUrls()).toEqual(['/recipes/r1?servings=12'])
  })
})

// --- The per-row base-amount hint --------------------------------------------

// A second, unmeasured ingredient: scale_line declines lines like this, so
// the backend answers `scaled: false` and the row must never carry a hint —
// the card's "Salt to taste shows no hint".
const ING_SALT = {
  id: 'i2', display: 'Salt to taste', restText: 'Salt to taste', unmeasured: true,
}
const RECIPE_TWO = { ...RECIPE, ingredients: [ING, ING_SALT] }
// The scale response the way the backend writes it (recipes._apply_view):
// `display` overwritten with the scaled line and `scaled` set only on rows
// whose amount actually moved. i9 has no base counterpart — the recipe was
// edited between the two reads — so it gets no hint either.
const SCALED_TWO = [
  { ...ING, display: '400 ml milk', restText: '400 ml milk', amountText: '400', unitText: 'ml', quantity: 400, scaled: true },
  { ...ING_SALT, scaled: false },
  { id: 'i9', display: '80 g new ingredient', restText: '80 g new ingredient', amountText: '80', unitText: 'g', scaled: true },
]

function serveScaled() {
  get.mockImplementation((raw) => {
    const path = String(raw || '')
    if (path.endsWith('/safety')) return Promise.resolve({ status: 'no_ingredients', screenedLines: 0 })
    if (path.includes('/versions')) return Promise.resolve({ items: [] })
    if (path === '/categories') return Promise.resolve([])
    if (path.includes('servings=')) return Promise.resolve({ ...RECIPE_TWO, ingredients: SCALED_TWO })
    return Promise.resolve(RECIPE_TWO)
  })
}

const hintEls = (w) => w.findAll('.ing-was')
const rowFor = (w, text) => w.findAll('.ing-list li').find((li) => li.text().includes(text))

describe('the per-row base-amount hint', () => {
  test('a scaled row shows the base line verbatim, joined by id', async () => {
    const w = await mountRecipe(serveScaled)
    await preset(w, '2x').trigger('click')
    await flushPromises()
    const hints = hintEls(w)
    expect(hints).toHaveLength(1)
    // The base `display` string as the serializer wrote it — no client-side
    // quantity math: '200 ml milk', not a halved figure computed from 400.
    expect(hints[0].text()).toBe('· was 200 ml milk')
  })

  test('rows the backend left unscaled, and rows with no base counterpart, show no hint', async () => {
    const w = await mountRecipe(serveScaled)
    await preset(w, '2x').trigger('click')
    await flushPromises()
    // Exactly one hint in the whole list: the row whose amount moved.
    expect(hintEls(w)).toHaveLength(1)
    expect(rowFor(w, 'Salt to taste').findAll('.ing-was')).toHaveLength(0)
    expect(rowFor(w, 'new ingredient').findAll('.ing-was')).toHaveLength(0)
  })

  test('the hint exists only while the view is scaled', async () => {
    const w = await mountRecipe(serveScaled)
    expect(hintEls(w)).toHaveLength(0) // base view: the recipe's own amounts
    await preset(w, '2x').trigger('click')
    await flushPromises()
    expect(hintEls(w)).toHaveLength(1)
    await preset(w, '1x').trigger('click')
    await flushPromises()
    expect(hintEls(w)).toHaveLength(0) // back to base: no difference to explain
  })

  test('the difference is carried by words, not colour alone', async () => {
    const w = await mountRecipe(serveScaled)
    await preset(w, '2x').trigger('click')
    await flushPromises()
    // The word "was" is the signal; the muted styling is decoration on top.
    expect(hintEls(w)[0].text()).toMatch(/^· was /)
  })
})

// --- Remembering the last committed count -------------------------------------

// The storage key the component owns (mymeal_ prefix, like mymeal_token and
// mymeal_theme). Hardcoded here on purpose: the key is a contract with
// already-stored values, so a rename must break this test, not silently
// orphan somebody's remembered count.
const SERVINGS_KEY = 'mymeal_recipe_servings_r1'
const stored = () => localStorage.getItem(SERVINGS_KEY)

describe('remembering the last committed count', () => {
  test('a commit writes the count; reopening the recipe restores it with no extra fetch', async () => {
    const w = await mountRecipe()
    expect(stored()).toBe(null) // opening alone never writes
    await field(w).setValue('3')
    await field(w).trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(stored()).toBe('3')
    // Reopen: a fresh mount of the same route, which is what navigation does.
    get.mockClear() // count only the reopened view's requests
    const w2 = await mountRecipe()
    expect(w2.vm.viewServings).toBe(3)
    expect(field(w2).element.value).toBe('3')
    // Restore seeds the view BEFORE the initial refresh: the one scale fetch
    // is the seeded view's own, and the recipe itself is read exactly once.
    expect(scaleUrls()).toEqual(['/recipes/r1?servings=3'])
    expect(get.mock.calls.filter(([p]) => String(p) === '/recipes/r1')).toHaveLength(1)
  })

  test('presets and the stepper write through the same hook', async () => {
    const w = await mountRecipe()
    await preset(w, '4x').trigger('click')
    await flushPromises()
    expect(stored()).toBe('8')
    await moreBtn(w).trigger('click')
    await flushPromises()
    expect(stored()).toBe('9')
  })

  test('"back to base" is remembered like any other commit', async () => {
    const w = await mountRecipe()
    await preset(w, '4x').trigger('click')
    await flushPromises()
    expect(stored()).toBe('8')
    await w.get('.reset-link').trigger('click')
    await flushPromises()
    expect(w.vm.viewServings).toBe(2)
    // The store now holds the base count, so the next open starts unscaled
    // instead of resurrecting the scale the reader explicitly dropped.
    expect(stored()).toBe('2')
  })

  test('an invalid entry is never written', async () => {
    for (const bad of ['1.5', 'abc', '', '0', '-1', '1e5']) {
      const w = await mountRecipe()
      await field(w).setValue(bad)
      await field(w).trigger('blur')
      await flushPromises()
      // Blur on garbage commits nothing — and, decisively, stores nothing.
      expect(stored()).toBe(null)
    }
  })

  test('a stored count is clamped to >= 1', async () => {
    for (const raw of ['0', '-3']) {
      get.mockClear()
      localStorage.setItem(SERVINGS_KEY, raw)
      const w = await mountRecipe()
      expect(w.vm.viewServings).toBe(1)
    }
  })

  test('an unusable stored value is ignored: the view starts at base', async () => {
    for (const bad of ['abc', '1.5', '', '9007199254740993', 'null']) {
      get.mockClear()
      localStorage.setItem(SERVINGS_KEY, bad)
      const w = await mountRecipe()
      expect(w.vm.viewServings).toBe(2)
      expect(scaleUrls()).toEqual([]) // base view: no scale fetch at all
    }
  })

  test('the URL wins over the stored count', async () => {
    routeState.query = { servings: '6' }
    localStorage.setItem(SERVINGS_KEY, '3')
    const w = await mountRecipe()
    expect(w.vm.viewServings).toBe(6)
    expect(field(w).element.value).toBe('6')
    expect(scaleUrls()).toEqual(['/recipes/r1?servings=6'])
  })

  test('an unusable URL value falls through to the stored count', async () => {
    routeState.query = { servings: 'abc' }
    localStorage.setItem(SERVINGS_KEY, '3')
    const w = await mountRecipe()
    expect(w.vm.viewServings).toBe(3)
  })

  test('the count is remembered per recipe, not globally', async () => {
    localStorage.setItem('mymeal_recipe_servings_r2', '6')
    const w = await mountRecipe()
    expect(w.vm.viewServings).toBe(2) // r1's own store is empty: base view
  })

  test('storage that throws (private mode) degrades to no memory, never to a crash', async () => {
    // Same stubbing approach as apiError.test.js: replace the global with one
    // whose methods throw for OUR key only, so the theme read still works.
    vi.stubGlobal('localStorage', {
      getItem: (k) => {
        if (String(k).startsWith('mymeal_recipe_servings')) throw new Error('denied')
        return null
      },
      setItem: (k) => {
        if (String(k).startsWith('mymeal_recipe_servings')) throw new Error('denied')
      },
      removeItem: () => {},
    })
    const w = await mountRecipe()
    expect(w.vm.viewServings).toBe(2) // the failed read is swallowed: base view
    await preset(w, '2x').trigger('click')
    await flushPromises()
    expect(w.vm.viewServings).toBe(4) // the commit still applies to the view…
    expect(scaleUrls()).toEqual(['/recipes/r1?servings=4']) // …and still fetches
    vi.unstubAllGlobals()
  })
})