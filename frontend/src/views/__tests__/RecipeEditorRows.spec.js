/**
 * Every way into the ingredient editor keeps the line it was given: a recipe,
 * an experiment, Tidy, a draft and an import's review. The rows themselves are
 * covered in utils/__tests__/ingredientEdit.spec.js; this is that each screen
 * uses them, because the one that built its own lost "2 dozen eggs".
 */
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest'

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useRoute: () => ({ path: '/recipes/r1', params: { id: 'r1' }, query: { mode: 'text' } }),
  onBeforeRouteLeave: () => {},
}))

const LINE = '2 dozen eggs, beaten'
const live = { id: 'i1', display: LINE, quantity: 2, unit: null, food: { name: 'egg' },
               note: '', qualifier: '', section: 'Top', freeText: false, refRecipe: null }
// As GET /recipes/:id answers: the line for reading, and the line that is stored.
const forReading = (i) => ({ ...i, display: `${i.display} (120 g)`, stored: { display: i.display, quantity: i.quantity } })
const loose = { ...live, id: 'i2', display: 'eggs, three', quantity: 0, food: null }
const flat = (i) => ({ ...i, unit: '', food: i.food?.name || '', refRecipeId: null })
const RECIPE = { id: 'r1', name: 'Omelette', servings: 2, ingredients: [live, loose],
                 steps: [], categories: [], tags: [], comments: [] }
const EXPERIMENT = { id: 'v1', kind: 'experiment', status: 'open', label: 'More eggs' }

const api = vi.hoisted(() => ({
  get: vi.fn(), post: vi.fn(), put: vi.fn(), del: vi.fn(), patch: vi.fn(), upload: vi.fn(), uploadPost: vi.fn(),
}))
const stream = vi.hoisted(() => ({ done: null }))
vi.mock('../../api', () => ({
  api, apiUrl: (p) => p, mediaUrl: (p) => p,
  streamPost: (url, body, onEvent) => { onEvent(stream.done); return Promise.resolve() },
}))

import RecipeBuilder from '../RecipeBuilder.vue'
import RecipeDetail from '../RecipeDetail.vue'
import RecipeImport from '../RecipeImport.vue'

const parsed = (display) => display === LINE
  ? { display, quantity: 2, unit: '', food: 'dozen eggs, beaten', note: '' }
  : { display, quantity: 0, unit: '', food: display, note: '' }

beforeEach(() => {
  api.get.mockImplementation(async (path) => {
    if (path === '/recipes/r1') return { ...RECIPE, ingredients: RECIPE.ingredients.map(forReading) }
    if (path === '/recipes/r1/versions') return { items: [EXPERIMENT] }
    if (path === '/recipes/r1/versions/v1') {
      return { ...EXPERIMENT, snapshot: { ...RECIPE, ingredients: RECIPE.ingredients.map(flat) } }
    }
    return []
  })
  api.post.mockImplementation(async (path, body) => {
    if (path === '/recipes/parse') return { ingredients: body.lines.map(parsed) }
    if (path === '/ai/parse-ingredients') {
      return { ingredients: body.lines.map((display) => ({ display, quantity: 24, unit: '', food: 'egg', note: 'beaten' })) }
    }
    if (path === '/ai/generate') return { name: 'Omelette', ingredients: [{ display: LINE }], steps: [] }
    return { id: 'new', ...RECIPE }
  })
  api.put.mockResolvedValue(RECIPE)
  window.scrollTo = vi.fn()
})
const mounted = []
afterEach(() => {
  while (mounted.length) mounted.pop().unmount()
  vi.clearAllMocks()
})

async function open(view) {
  const w = mount(view, { global: { plugins: [createPinia()], stubs: { 'router-link': true } } })
  mounted.push(w)
  await flushPromises()
  return w
}
async function press(w, text) {
  await w.findAll('button').find((b) => b.text() === text).trigger('click')
  await flushPromises()
}
const sent = () => api.put.mock.calls.at(-1)[1].ingredients

describe('a recipe opened in the editor', () => {
  test('is saved as it came', async () => {
    const w = await open(RecipeDetail)
    await press(w, 'Edit')
    await press(w, 'Save')
    expect(sent().map((i) => [i.display, i.quantity, i.food, i.section])).toEqual(
      [[LINE, 2, 'egg', 'Top'], ['eggs, three', 0, '', 'Top']])
  })

  test('shows the words no box holds, and a line it cannot split as text', async () => {
    const w = await open(RecipeDetail)
    await press(w, 'Edit')
    const [split, whole] = w.findAll('.ing-row')
    expect(split.get('[aria-label="Quantity"]').element.value).toBe('2 dozen')
    expect(split.text()).toContain(`Saved as “${LINE}”`)
    expect(whole.find('[aria-label="Quantity"]').exists()).toBe(false)
    const box = whole.get('.ftxt')
    expect(box.element.value).toBe('eggs, three')
    expect(whole.get(`#${box.attributes('aria-describedby')}`).text()).toContain('Kept as written')

    await split.get('[aria-label="Note"]').setValue('cold')
    expect(split.text()).toContain(`Saved as “${LINE}, cold”`)
    await box.setValue('eggs, four')
    expect(whole.text()).toContain('reads it again when you save')
    await press(w, 'Save')
    expect(sent().map((i) => i.display)).toEqual([`${LINE}, cold`, 'eggs, four'])
    expect(api.post).toHaveBeenCalledWith('/recipes/parse', { lines: ['eggs, four'] })
  })

  test('is tidied without losing its line', async () => {
    const w = await open(RecipeDetail)
    await press(w, 'Edit')
    await press(w, '✨ Tidy up with AI')
    await press(w, 'Save')
    expect(sent()[0]).toMatchObject({ display: LINE, food: 'egg', section: 'Top' })
  })
})

test('the JSON export holds the stored lines, to be imported again', async () => {
  let blob
  URL.createObjectURL = (b) => { blob = b; return 'blob:x' }
  URL.revokeObjectURL = () => {}
  const w = await open(RecipeDetail)
  await press(w, '⬇ JSON')
  expect(JSON.parse(await blob.text()).ingredients).toEqual([LINE, 'eggs, three'])
})

test('an experiment is saved as it came', async () => {
  const w = await open(RecipeDetail)
  await press(w, '✎ Edit')
  expect(w.findAll('.ing-row')[0].get('[aria-label="Quantity"]').element.value).toBe('2 dozen')
  await press(w, 'Save')
  expect(api.put.mock.calls.at(-1)[0]).toBe('/recipes/r1/versions/v1')
  expect(sent().map((i) => [i.display, i.quantity, i.food])).toEqual(
    [[LINE, 2, 'egg'], ['eggs, three', 0, '']])
})

test('a draft keeps the lines it was written with', async () => {
  const w = await open(RecipeBuilder)
  await w.get('input[placeholder^="e.g. a cozy"]').setValue('omelette')
  await press(w, 'Draft')
  await press(w, 'Save recipe')
  const [, body] = api.post.mock.calls.find(([path]) => path === '/recipes')
  expect(body.ingredients).toMatchObject([{ display: LINE, food: 'eggs' }])
})

test('an import review changes only the lines it was asked to', async () => {
  const pinch = { ...live, display: '1 good pinch flaky salt', quantity: 1, food: { name: 'salt' }, qualifier: 'flaky', note: 'crushed' }
  stream.done = { type: 'done', id: 'r1', name: 'Omelette', warnings: [], ingredients: [pinch, live],
                  ingredientProposals: [{ display: LINE, quantity: 24, unit: '', food: 'egg', note: 'beaten', confidence: 1 }] }
  const w = await open(RecipeImport)
  await w.get('textarea').setValue('x')
  await press(w, 'Import')
  const keep = w.find('input[type="checkbox"]')
  if (!keep.element.checked) await keep.setValue(true)
  await press(w, 'Use these')
  expect(sent()).toMatchObject([
    { display: '1 good pinch flaky salt', quantity: 1, food: 'salt', qualifier: 'flaky', note: 'crushed' },
    { display: LINE, quantity: 24, food: 'egg', note: 'beaten', section: 'Top' }])
})
