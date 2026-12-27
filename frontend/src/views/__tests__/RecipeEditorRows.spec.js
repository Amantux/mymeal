/**
 * Every way into the ingredient editor keeps the line it was given: a recipe,
 * an experiment, Tidy, a draft and an import's review. The rows themselves are
 * covered in utils/__tests__/ingredientEdit.spec.js; this is that each screen
 * uses them, because the one that built its own lost "2 dozen eggs".
 */
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, getActivePinia } from 'pinia'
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
import Toasts from '../../components/Toasts.vue'
import { useUI } from '../../stores/ui'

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
      return { ingredients: body.lines.map((display, line) => ({ line, display, quantity: 24, unit: '', food: 'egg', note: 'beaten' })) }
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
    expect(api.post).toHaveBeenCalledWith('/recipes/parse', {
      lines: ['eggs, four'], was: [{ display: 'eggs, three', food: '', qualifier: '', note: '' }] })
  })

  test('is tidied without losing its line', async () => {
    const w = await open(RecipeDetail)
    await press(w, 'Edit')
    await press(w, '✨ Tidy up with AI')
    await press(w, 'Save')
    expect(sent()[0]).toMatchObject({ display: LINE, food: 'egg', section: 'Top' })
  })
})

describe('what a line does not say', () => {
  const went = (...gone) => ({ stays: { food: '', qualifier: '', note: '' }, gone })
  const oat = { ...live, display: '250 ml whole milk', quantity: 250, unit: { name: 'ml' },
                food: { name: 'oat milk' }, note: '', section: '' }
  beforeEach(() => {
    const get = api.get.getMockImplementation()
    api.get.mockImplementation(async (path) => (path === '/recipes/r1'
      ? { ...RECIPE, ingredients: [forReading(oat)] } : get(path)))
  })
  const toasts = () => useUI().toasts.map((t) => t.message ?? t.text ?? t.msg)

  test('is shown with the reason, and kept when the line is edited', async () => {
    const w = await open(RecipeDetail)
    await press(w, 'Edit')
    expect(w.get('.kept').text()).toContain("oat milk is kept as its food, because the line doesn't say it.")
    expect(w.get('.kept').text()).toContain('The allergen list does not read it')
    await w.get('.ftxt').setValue('300 ml whole milk')
    expect(w.get('.kept').text()).toContain('It goes only if the line now names another food.')
    await press(w, 'Save')
    expect(sent()).toMatchObject([{ display: '300 ml whole milk', food: 'oat milk' }])
    expect(toasts()).toEqual(['Saved'])
  })

  test('is taken out with one tap, and put back with another', async () => {
    const post = api.post.getMockImplementation()
    api.post.mockImplementation(async (path, body) => (path === '/recipes/parse'
      ? { ingredients: body.lines.map((display) => ({ display, quantity: 250, unit: 'ml', food: 'whole milk', note: '' })) }
      : post(path, body)))
    const w = await open(RecipeDetail)
    await press(w, 'Edit')
    await press(w, 'Take it out')
    expect(w.get('.kept').text()).toContain('oat milk goes when you save.')
    expect(w.text()).not.toContain('reads it as')
    await press(w, 'Keep it')
    expect(w.text()).toContain('reads it as “250 ml oat milk”')
    await press(w, 'Take it out')
    await press(w, 'Save')
    expect(sent()).toMatchObject([{ display: '250 ml whole milk', food: 'whole milk' }])
  })

  test('goes with another food, and the page says so', async () => {
    const post = api.post.getMockImplementation()
    api.post.mockImplementation(async (path, body) => (path === '/recipes/parse'
      ? { ingredients: body.lines.map((display) => ({ display, quantity: 2, unit: 'tbsp', food: 'olive oil', note: '', ...went('oat milk') })) }
      : post(path, body)))
    const w = await open(RecipeDetail)
    await press(w, 'Edit')
    await w.get('.ftxt').setValue('2 tbsp olive oil')
    await press(w, 'Save')
    expect(sent()).toMatchObject([{ food: 'olive oil' }])
    expect(toasts()).toEqual(['Saved. “oat milk” went, because the line now says “2 tbsp olive oil”.'])
  })

  test('stays through Tidy, unless the line was edited into another food', async () => {
    const post = api.post.getMockImplementation()
    api.post.mockImplementation(async (path, body) => {
      const as = (food, more) => ({ ingredients: body.lines.map((display, line) => ({ line, display, quantity: 2, unit: 'tbsp', food, note: '', ...more })) })
      if (path === '/recipes/parse') return as('olive oil', went('oat milk'))
      if (path === '/ai/parse-ingredients') return as(body.lines[0].includes('oil') ? 'olive oil' : 'milk')
      return post(path, body)
    })
    api.put.mockImplementation(async () => ({ ...RECIPE, ingredients: [forReading(oat)] }))
    const w = await open(RecipeDetail)
    await press(w, 'Edit')
    await press(w, '✨ Tidy up with AI')
    await press(w, 'Save')
    expect(sent()).toMatchObject([{ display: '250 ml whole milk', food: 'oat milk' }])

    await press(w, 'Edit')
    await w.get('.ftxt').setValue('2 tbsp olive oil')
    await press(w, '✨ Tidy up with AI')
    expect(toasts().at(-1)).toContain('“oat milk” went')
    await press(w, 'Save')
    expect(sent()).toMatchObject([{ display: '2 tbsp olive oil', food: 'olive oil' }])
  })

  test('a kept variety says that the allergen list does not read it', async () => {
    const get = api.get.getMockImplementation()
    api.get.mockImplementation(async (path) => (path === '/recipes/r1'
      ? { ...RECIPE, ingredients: [forReading({ ...oat, food: { name: 'whole milk' }, qualifier: 'lactose-free' })] } : get(path)))
    const w = await open(RecipeDetail)
    await press(w, 'Edit')
    expect(w.get('.kept').text()).toContain('lactose-free is kept as its variety')
    expect(w.get('.kept').text()).toContain('The allergen list does not read it')
  })

  test('a kept note says when it goes', async () => {
    const get = api.get.getMockImplementation()
    api.get.mockImplementation(async (path) => (path === '/recipes/r1'
      ? { ...RECIPE, ingredients: [forReading({ ...oat, display: 'whole milk, 250 ml', food: { name: 'whole milk' }, note: 'or almond' })] } : get(path)))
    const w = await open(RecipeDetail)
    await press(w, 'Edit')
    expect(w.get('.kept').text()).not.toContain('goes only if')
    await w.get('.ftxt').setValue('300 ml whole milk, warm')
    expect(w.get('.kept').text()).toContain('It can matter for an allergy.')
    expect(w.get('.kept').text()).toContain('goes only if the line may now be about another food and the note is a claim')
  })

  test('a claim goes when the food is changed in its box, and the page says so until that is closed', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout'] })
    const get = api.get.getMockImplementation(), post = api.post.getMockImplementation()
    api.get.mockImplementation(async (path) => (path === '/recipes/r1'
      ? { ...RECIPE, ingredients: [forReading({ ...oat, display: '250 ml milk', food: { name: 'milk' }, note: 'dairy-free' })] } : get(path)))
    api.post.mockImplementation(async (path, body) => (path === '/recipes/parse'
      ? { ingredients: body.lines.map((display) => ({ display, quantity: 250, unit: 'ml', food: 'cheddar', note: '', ...went('dairy-free') })) }
      : post(path, body)))
    api.put.mockImplementation(() => api.get('/recipes/r1'))
    const w = await open(RecipeDetail)
    await press(w, 'Edit')
    await w.get('input[aria-label="Quantity"]').setValue('250')
    await press(w, 'Save')
    expect(api.post).not.toHaveBeenCalledWith('/recipes/parse', expect.anything())     // nothing to ask
    useUI().toasts = []
    await press(w, 'Edit')
    await w.get('input[aria-label="Ingredient"]').setValue('cheddar')
    await press(w, 'Save')
    expect(api.post).toHaveBeenCalledWith('/recipes/parse', {
      lines: ['250 ml cheddar'], was: [{ display: '250 ml milk', qualifier: '', note: 'dairy-free' }] })
    expect(sent()).toMatchObject([{ display: '250 ml cheddar', food: 'cheddar', note: '' }])
    useUI().toast('Something else')
    useUI().error('Broken')
    vi.advanceTimersByTime(60000)
    expect(toasts().pop()).toBe('Broken')
    useUI().dismiss(useUI().toasts.at(-1).id)
    expect(toasts()).toEqual(['Saved. “dairy-free” went, because the line now says “250 ml cheddar”.'])
    vi.useRealTimers()
    const shown = mount(Toasts, { global: { plugins: [getActivePinia()] } })
    await shown.get('[aria-label="Dismiss"]').trigger('click')
    expect(toasts()).toEqual([])
  })

  test('a claim in the line itself is asked about when the food is changed', async () => {
    const get = api.get.getMockImplementation()
    api.get.mockImplementation(async (path) => (path === '/recipes/r1'
      ? { ...RECIPE, ingredients: [forReading({ ...oat, display: '250 ml milk (dairy-free)', food: { name: 'milk' }, note: '' })] } : get(path)))
    const w = await open(RecipeDetail)
    await press(w, 'Edit')
    expect(w.text()).not.toContain('Is that true')
    await w.get('input[aria-label="Ingredient"]').setValue('cheddar')
    expect(w.get('.kept').text()).toBe('The line still says dairy-free. Is that true of cheddar?')
    await press(w, 'Save')
    expect(sent()).toMatchObject([{ display: '250 ml cheddar (dairy-free)', food: 'cheddar' }])
  })

  test('Tidy says what the AI added, and which lines got no sure answer', async () => {
    const get = api.get.getMockImplementation(), post = api.post.getMockImplementation()
    api.get.mockImplementation(async (path) => (path === '/recipes/r1'
      ? { ...RECIPE, ingredients: [forReading(oat), forReading({ ...loose, display: 'eggs, three' })] } : get(path)))
    api.post.mockImplementation(async (path, body) => (path === '/ai/parse-ingredients'
      ? { ingredients: [
        { line: 1, display: 'eggs, three', quantity: 3, unit: '', food: 'egg', note: '', invented: ['vegan'] },
        { line: null, display: 'milk', quantity: 9, unit: 'l', food: 'cream', note: '', invented: ['x'] }] }
      : post(path, body)))
    const w = await open(RecipeDetail)
    await press(w, 'Edit')
    await press(w, '✨ Tidy up with AI')
    expect(toasts()).toEqual(['Tidied ingredients. The AI added “vegan” for “eggs, three”. '
      + "The line doesn't say that, so it was left out. 1 line was left as before, because the AI gave no clear answer for it."])
    await press(w, 'Save')
    expect(sent()).toMatchObject([{ display: '250 ml whole milk', food: 'oat milk' }, { display: 'eggs, three', food: 'egg' }])
  })

  test('the button begins its spoken name with what it shows', async () => {
    const w = await open(RecipeDetail)
    await press(w, 'Edit')
    const button = w.get('.kept button')
    for (const shown of ['Take it out', 'Keep it']) {
      expect([button.text(), button.attributes('aria-label')]).toEqual([shown, `${shown}: oat milk`])
      await button.trigger('click')
    }
  })

  test.each(['tidied again', 'saved'])('on the new-recipe page the same holds when it is %s', async (how) => {
    const post = api.post.getMockImplementation()
    api.post.mockImplementation(async (path, body) => {
      if (path === '/ai/generate') return { name: 'Cake', ingredients: [{ display: 'eggs, three' }], steps: [] }
      if (path === '/ai/parse-ingredients') {
        return { ingredients: body.lines.map((display, line) => ({ line, display, quantity: 3, unit: '', food: display.includes('oil') ? 'olive oil' : 'duck egg', note: '', invented: ['vegan'] })) }
      }
      if (path === '/recipes/parse' && body.was) {
        return { ingredients: body.lines.map((display) => ({ display, quantity: 2, unit: 'tbsp', food: 'olive oil', note: '', ...went('duck egg') })) }
      }
      return post(path, body)
    })
    const w = await open(RecipeBuilder)
    await w.get('input[placeholder^="e.g. a cozy"]').setValue('cake')
    await press(w, 'Draft')
    const tidy = async () => {
      await w.findAll('button').find((b) => /Structure|Tidy/.test(b.text())).trigger('click')
      await flushPromises()
    }
    await tidy()
    expect(toasts().at(-1)).toContain('Structured 1 ingredient. The AI added “vegan” for “eggs, three”.')
    expect(w.get('.kept').text()).toContain('duck egg is kept')
    await w.get('.ftxt').setValue('olive oil, a splash')
    if (how === 'saved') await press(w, 'Save recipe')
    else await tidy()
    expect(api.post).toHaveBeenCalledWith('/recipes/parse',
      { lines: ['olive oil, a splash'], was: [{ display: 'eggs, three', food: 'duck egg', qualifier: '', note: '' }] })
    expect(toasts().at(-1)).toContain('“duck egg” went, because')
  })

  test('an experiment says what went, too', async () => {
    const get = api.get.getMockImplementation(), post = api.post.getMockImplementation()
    api.get.mockImplementation(async (path) => (path === '/recipes/r1/versions/v1'
      ? { ...EXPERIMENT, snapshot: { ...RECIPE, ingredients: [{ ...flat(oat), unit: 'ml' }] } } : get(path)))
    api.post.mockImplementation(async (path, body) => (path === '/recipes/parse'
      ? { ingredients: body.lines.map((display) => ({ display, quantity: 2, unit: 'tbsp', food: 'olive oil', note: '', ...went('oat milk') })) }
      : post(path, body)))
    const w = await open(RecipeDetail)
    await press(w, '✎ Edit')
    await w.get('.ftxt').setValue('2 tbsp olive oil')
    await press(w, 'Save')
    expect(toasts().at(-1)).toContain('Experiment saved. “oat milk” went')
  })

  test('goes into the line when it becomes free text', async () => {
    const w = await open(RecipeDetail)
    await press(w, 'Edit')
    await w.get('[aria-label="Write this line as free text"]').trigger('click')
    expect(w.get('.ftxt').element.value).toBe('250 ml whole milk, oat milk')
  })

  test('stays out of the free text when it was taken out', async () => {
    const w = await open(RecipeDetail)
    await press(w, 'Edit')
    await press(w, 'Take it out')
    await w.get('[aria-label="Write this line as free text"]').trigger('click')
    expect(w.get('.ftxt').element.value).toBe('250 ml whole milk')
    await press(w, 'Save')
    expect(sent()).toMatchObject([{ display: '250 ml whole milk', freeText: true, food: '' }])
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
