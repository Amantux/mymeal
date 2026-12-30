/** Weights on: the weight leads, and what is missing is looked up. */
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useRoute: () => ({ path: '/recipes/r1', params: { id: 'r1' }, query: {} }),
  onBeforeRouteLeave: () => {},
}))
const { get, post, put } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn() }))
vi.mock('../../api', () => ({
  api: { get, post, put, del: vi.fn(), patch: vi.fn(), upload: vi.fn(), uploadPost: vi.fn() },
  apiUrl: (p) => p, mediaUrl: (p) => p, streamPost: vi.fn(),
}))
import RecipeDetail from '../RecipeDetail.vue'

const SALT = { id: 'i1', display: '1/2 tsp salt', amountText: '1/2', unitText: 'tsp', restText: 'salt' }
const ODD = { id: 'i2', display: '1 cup zorblax', amountText: '1', unitText: 'cup', restText: 'zorblax' }
const EGG = { id: 'i3', display: '1 large egg', amountText: '1', unitText: '', restText: 'large egg' }
const FOUND = { id: 'c1', unit: 'cup', food: 'zorblax', grams: 80, sourceUrl: 'https://www.example.com/z' }
let odd, page
beforeEach(() => {
  odd = { ...ODD, weightMissing: true }
  get.mockReset().mockImplementation((path) => {
    if (path.endsWith('/safety')) return Promise.resolve({ status: 'no_ingredients', screenedLines: 0 })
    if (path.includes('/versions')) return Promise.resolve({ items: [] })
    if (path === '/categories') return Promise.resolve([])
    const weighed = path.includes('units=weight')
    return Promise.resolve({
      id: 'r1', slug: 'r1', name: 'R', servings: 2, steps: [], tags: [], categories: [], videos: [],
      ingredients: weighed
        ? [{ ...SALT, display: '1/2 tsp salt (3 g)', restText: 'salt (3 g)', weightText: '3 g', weightFood: 'salt', weightMeasure: '1/2 tsp' }, odd, EGG]
        : [SALT, ODD, EGG],
    })
  })
  post.mockReset().mockResolvedValue({ found: false, reason: 'not_found' })
  put.mockReset().mockResolvedValue({})
})
afterEach(() => page.unmount())

async function open() {
  page = mount(RecipeDetail, {
    global: { plugins: [createPinia()], stubs: { RouterLink: true, teleport: true } },
  })
  await flushPromises()
}
const button = (text) => page.findAll('button').find((b) => b.text().includes(text))
const rows = () => page.findAll('.ing-list li').map((li) =>
  [li.find('.ing-amt').text(), li.find('.ing-food').text()])

test('the weight is in the amount column and the spoon behind the food', async () => {
  await open()
  expect(rows()[0]).toEqual(['1/2 tsp', 'salt'])
  await button('Weights').trigger('click')
  await flushPromises()
  expect(rows()).toEqual([['3 g', 'salt (1/2 tsp)'], ['1 cup', 'zorblax'], ['1', 'large egg']])
  await button('Weights').trigger('click')
  await flushPromises()
  expect(rows()[0]).toEqual(['1/2 tsp', 'salt'])
})

test('only what is missing is looked up, and what is found waits for a person', async () => {
  await open()
  expect(post).not.toHaveBeenCalled()
  post.mockImplementation(() => { odd = { ...odd, weightFound: FOUND }; return Promise.resolve({ found: true }) })
  await button('Weights').trigger('click')
  await flushPromises()
  expect(post.mock.calls).toEqual([['/recipes/r1/weights', { ingredientId: 'i2' }]])
  expect(page.find('.found-weights').text()).toContain('1 cup of zorblax ≈ 80 g')
  expect(page.find('.found-weights a').text()).toBe('Source: example.com ↗')
  expect(put).not.toHaveBeenCalled()

  put.mockImplementation(() => { odd = { ...ODD, weightText: '80 g', weightFood: 'zorblax', weightMeasure: '1 cup', weightSource: FOUND.sourceUrl }; return Promise.resolve({}) })
  await button('Approve').trigger('click')
  await flushPromises()
  expect(put).toHaveBeenCalledWith('/conversions/c1', { status: 'confirmed' })
  expect(rows()[1]).toEqual(['80 g', 'zorblax (1 cup)source ↗'])
  expect(page.find('.ing-list a').attributes('href')).toBe(FOUND.sourceUrl)
})

test.each([
  ['not_found', 'No weight yet for zorblax.'],
  ['no_search', 'Claude or OpenAI'],
  ['busy', 'Edibl is busy'],
  ['failed', 'The search didn’t work'],
])('says why a weight is still missing: %s', async (reason, said) => {
  post.mockResolvedValue({ found: false, reason })
  await open()
  await button('Weights').trigger('click')
  await flushPromises()
  expect(page.find('.found-weights').text()).toContain(said)
})

test('what was not found is searched for again only when asked', async () => {
  await open()
  await button('Weights').trigger('click')
  await flushPromises()
  await button('Search again').trigger('click')
  await flushPromises()
  expect(post.mock.calls.map((c) => c[1])).toEqual([
    { ingredientId: 'i2' }, { ingredientId: 'i2', again: true }])
})

test.each(['leaving the page', 'turning Weights off'])('%s stops the searches', async (how) => {
  const usual = get.getMockImplementation()
  get.mockImplementation(async (path) => {
    const got = await usual(path)
    if (path.includes('units=weight')) got.ingredients.push({ ...odd, id: 'i4' }, { ...odd, id: 'i5' })
    return got
  })
  let answer
  post.mockImplementation(() => new Promise((r) => { answer = r }))
  await open()
  await button('Weights').trigger('click')
  await flushPromises()
  expect(post).toHaveBeenCalledTimes(1)
  if (how.startsWith('leaving')) page.unmount()
  else await button('Weights').trigger('click')
  answer({ found: false, reason: 'not_found' })
  await flushPromises()
  expect(post).toHaveBeenCalledTimes(1)
})

test('a rejected find goes away and is not looked up again by itself', async () => {
  odd = { ...odd, weightFound: FOUND }
  await open()
  await button('Weights').trigger('click')
  await flushPromises()
  put.mockImplementation(() => { odd = { ...ODD, weightMissing: true }; return Promise.resolve({}) })
  await button('Reject').trigger('click')
  await flushPromises()
  expect(put).toHaveBeenCalledWith('/conversions/c1', { status: 'rejected' })
  expect(post).not.toHaveBeenCalled()
  expect(page.find('.found-weights').text()).toContain('No weight yet for zorblax. Search again')
  expect(rows()[1]).toEqual(['1 cup', 'zorblax'])
})
