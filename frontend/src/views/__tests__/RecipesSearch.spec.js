/** Whatever comes back late, the list is the one that was asked for last. */
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))
const { get } = vi.hoisted(() => ({ get: vi.fn() }))
vi.mock('../../api', () => ({ api: { get }, mediaUrl: (p) => p }))

import Recipes from '../Recipes.vue'
import { useUI } from '../../stores/ui'

const named = (...names) => ({ items: names.map((name) => ({ id: name, name, tags: [], categories: [] })) })
let w, waiting
beforeEach(async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  setActivePinia(createPinia())
  get.mockReset()
  get.mockImplementation(async (path) => (path === '/categories' ? [] : named('Pie', 'Racer salad')))
  w = mount(Recipes)
  await flushPromises()
  waiting = []
  get.mockImplementation((path) => (path === '/categories' ? Promise.resolve([])
    : new Promise((done, fail) => { waiting.push({ path, done, fail }) })))
})
afterEach(() => { w.unmount(); vi.useRealTimers() })

const titles = () => w.findAll('.title').map((t) => t.text())
async function search(q) {
  await w.get('input[placeholder="Search recipes…"]').setValue(q)
  vi.advanceTimersByTime(200)
  await flushPromises()
}

test('a late refresh does not put all recipes under a search', async () => {
  useUI().dataChanged()
  await flushPromises()
  await search('racer')
  expect(waiting.map((r) => r.path)).toEqual(['/recipes', '/recipes?q=racer'])
  waiting[1].done(named('Racer salad'))
  await flushPromises()
  waiting[0].done(named('Pie', 'Racer salad'))
  await flushPromises()
  expect(titles()).toEqual(['Racer salad'])
})

test('a late answer or failure of an older search changes nothing', async () => {
  await search('r')
  await search('ra')
  await search('rac')
  waiting[0].done(named('Pie'))
  await flushPromises()
  expect(w.find('.skeleton').exists()).toBe(true)         // still waiting for the last one
  waiting[2].done(named('Racer salad'))
  await flushPromises()
  waiting[1].fail(new Error('Too slow'))
  await flushPromises()
  expect(titles()).toEqual(['Racer salad'])
  expect(w.text()).not.toContain('Too slow')
})

test('of two refreshes the newest counts', async () => {
  useUI().dataChanged()
  await flushPromises()
  useUI().dataChanged()
  await flushPromises()
  waiting[1].done(named('Pie'))
  await flushPromises()
  waiting[0].done(named('Pie', 'Racer salad'))
  await flushPromises()
  expect(titles()).toEqual(['Pie'])
})

test('a late refresh does not hide that the search failed', async () => {
  useUI().dataChanged()
  await flushPromises()
  await search('racer')
  waiting[1].fail(new Error('Search is down'))
  await flushPromises()
  waiting[0].done(named('Pie'))
  await flushPromises()
  expect(w.text()).toContain('Search is down')
})
