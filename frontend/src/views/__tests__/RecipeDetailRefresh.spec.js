/** An open recipe follows what is changed elsewhere, and nothing old gets over it. */
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useRoute: () => ({ path: '/recipes/r1', params: { id: 'r1' }, query: {} }),
  onBeforeRouteLeave: () => {},
}))
const { get, put } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }))
vi.mock('../../api', () => ({
  api: { get, put, post: vi.fn(async () => ({ ingredients: [] })), del: vi.fn(), patch: vi.fn() },
  apiUrl: (p) => p, mediaUrl: (p) => p, streamPost: vi.fn(),
}))

import RecipeDetail from '../RecipeDetail.vue'
import { useUI } from '../../stores/ui'

const recipe = (food, more = {}) => ({
  id: 'r1', name: `Dish with ${food}`, servings: 2, steps: [], tags: [], categories: [], videos: [],
  ingredients: [{ id: 'i1', display: `1 cup ${food}`, quantity: 1, unit: { name: 'cup' }, food: { name: food } }], ...more,
})
const panel = (label) => ({
  status: 'screened', screenedLines: 1, fullyScreened: true, rulesetVersions: {}, diets: [], coverage: [],
  allergens: [{ key: label, label, state: 'contains', stateText: 'contains', needsReview: false, evidence: [] }],
})
const later = () => { let done, fail; const p = new Promise((a, b) => { done = a; fail = b }); return { p, done, fail } }

let now, w
beforeEach(() => {
  setActivePinia(createPinia())
  now = { recipe: () => recipe('milk'), panel: () => panel('Milk'), scaled: () => recipe('milk') }
  get.mockReset()
  get.mockImplementation(async (path) => {
    if (path === '/recipes/r1') return now.recipe()
    if (path === '/recipes/r1/safety') return now.panel()
    if (path.startsWith('/recipes/r1?')) return now.scaled(path)
    return path.includes('/versions') ? { items: [] } : []
  })
  put.mockReset()
})
afterEach(() => w.unmount())

const open = async () => { w = mount(RecipeDetail, { global: { stubs: { 'router-link': true } } }); await flushPromises() }
const changed = async () => { useUI().dataChanged(); await flushPromises() }
const press = async (text) => { await w.findAll('button').find((b) => b.text() === text).trigger('click'); await flushPromises() }
const renamed = (food, label) => { now.recipe = () => recipe(food); now.panel = () => panel(label) }
const asked = (path) => get.mock.calls.filter(([p]) => p === path).length

test('shows a renamed food and what it contains', async () => {
  await open()
  expect(w.text()).toContain('Milk')
  renamed('cashews', 'Tree nuts')
  await changed()
  expect(w.get('h1').text()).toBe('Dish with cashews')
  expect(w.text()).toContain('Tree nuts')
  expect(w.text()).not.toContain('Milk')
})

test('neither changes without the other', async () => {
  await open()
  const slow = later()
  now.recipe = () => recipe('cashews')
  now.panel = () => slow.p
  await changed()
  expect(w.get('h1').text()).toBe('Dish with milk')
  slow.done(panel('Tree nuts'))
  await flushPromises()
  expect(w.get('h1').text()).toBe('Dish with cashews')
})

test('a panel that could not be read is said, and the old one does not stay', async () => {
  await open()
  renamed('cashews')
  now.panel = async () => { throw new Error('No screening') }
  await changed()
  expect(w.get('h1').text()).toBe('Dish with cashews')
  expect(w.text()).toContain('No screening')
  expect(w.text()).not.toContain('Milk')
})

test('what is on the page stays when the recipe cannot be read', async () => {
  await open()
  now.recipe = async () => { throw new Error('Offline') }
  now.panel = async () => { throw new Error('Offline') }
  await changed()
  expect(w.get('h1').text()).toBe('Dish with milk')
  expect(w.text()).toContain('Milk')
  expect(useUI().toasts).toEqual([])
})

test('waits while the recipe is edited', async () => {
  await open()
  await press('Edit')
  renamed('cashews', 'Tree nuts')
  await changed()
  expect(asked('/recipes/r1')).toBe(1)
  await press('Cancel')
  expect(w.get('h1').text()).toBe('Dish with cashews')
  await press('Edit')
  await press('Cancel')
  expect(asked('/recipes/r1')).toBe(2)          // nothing was missed this time
})

test('an answer that comes while the recipe is edited waits too', async () => {
  await open()
  const slow = later()
  now.recipe = () => slow.p
  await changed()
  await press('Edit')
  slow.done(recipe('oats'))
  await flushPromises()
  renamed('cashews', 'Tree nuts')
  await press('Cancel')
  expect(w.get('h1').text()).toBe('Dish with cashews')
})

test('an answer from before a save does not undo it', async () => {
  await open()
  const slow = later()
  now.recipe = () => slow.p
  await changed()
  await press('Edit')
  put.mockResolvedValue(recipe('butter'))
  await press('Save')
  slow.done(recipe('milk'))
  await flushPromises()
  expect(w.get('h1').text()).toBe('Dish with butter')
})

test('only the newest answer counts', async () => {
  await open()
  const slow = later()
  now.recipe = () => slow.p
  await changed()
  renamed('cashews', 'Tree nuts')
  await changed()
  slow.done(recipe('oats'))
  await flushPromises()
  expect(w.get('h1').text()).toBe('Dish with cashews')
})

test('an old answer that comes first does not shut out the newest', async () => {
  await open()
  const old = later()
  const newest = later()
  now.recipe = () => old.p
  await changed()
  now.recipe = () => newest.p
  await changed()
  old.done(recipe('oats'))
  await flushPromises()
  expect(w.get('h1').text()).toBe('Dish with milk')
  newest.done(recipe('cashews'))
  await flushPromises()
  expect(w.get('h1').text()).toBe('Dish with cashews')
})

test.each(['answers', 'fails'])('the panel asks once, and stays when an older screening %s late', async (how) => {
  const slow = later()
  now.panel = () => slow.p
  await open()
  renamed('cashews', 'Tree nuts')
  await changed()
  expect(asked('/recipes/r1/safety')).toBe(2)
  expect(w.text()).toContain('Tree nuts')
  if (how === 'fails') slow.fail(new Error('Too slow'))
  else slow.done(panel('Milk'))
  await flushPromises()
  expect(w.text()).toContain('Tree nuts')
  expect(w.text()).not.toContain('Too slow')
})

test('what a linked recipe is made of is asked for again, when it is shown', async () => {
  const linked = { id: 'i2', display: '1 batch sauce', quantity: 1, refRecipe: { id: 's1', name: 'sauce' }, refRecipeId: 's1' }
  const withSauce = (food) => {
    now.recipe = () => recipe('milk', { ingredients: [linked] })
    now.scaled = () => ({ expandedComponents: [{ component: { id: 's1', name: 'sauce' }, multiplier: 1, ingredients: [{ display: food, quantity: 0 }] }] })
  }
  withSauce('peanuts')
  await open()
  await changed()
  expect(asked('/recipes/r1?components=expand')).toBe(0)
  await press('Show what they are made of')
  expect(w.text()).toContain('peanuts')
  withSauce('walnuts')
  await changed()
  expect(w.text()).toContain('walnuts')
  expect(asked('/recipes/r1?components=expand')).toBe(2)
})

test('keeps the servings that were chosen, and follows the recipe otherwise', async () => {
  await open()
  now.recipe = () => recipe('milk', { servings: 4 })
  await changed()
  expect(w.get('input[inputmode="numeric"]').element.value).toBe('4')
  now.scaled = (path) => recipe(`oats ${path.match(/servings=(\d+)/)[1]}`)
  await w.get('input[inputmode="numeric"]').setValue('8')
  await w.get('input[inputmode="numeric"]').trigger('blur')
  await flushPromises()
  now.scaled = (path) => recipe(`cashews ${path.match(/servings=(\d+)/)[1]}`)
  await changed()
  expect(w.get('input[inputmode="numeric"]').element.value).toBe('8')
  expect(w.text()).toContain('cashews 8')
})

test('a change during the first load is not lost', async () => {
  const slow = later()
  now.recipe = () => slow.p
  await open()
  await changed()
  renamed('cashews', 'Tree nuts')
  slow.done(recipe('milk'))
  await flushPromises()
  expect(w.get('h1').text()).toBe('Dish with cashews')
})
