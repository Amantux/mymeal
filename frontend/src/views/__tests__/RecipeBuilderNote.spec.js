/**
 * What the editor sends for a note typed beside an ingredient: in the line AND
 * by itself. backend/tests/test_recipe_safety.py screens this same payload, so
 * a change here has to be made there as well.
 */
import { readFileSync } from 'node:fs'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { expect, test, vi } from 'vitest'

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useRoute: () => ({ path: '/recipes/new', params: {}, query: {} }),
  onBeforeRouteLeave: () => {},
}))
const api = vi.hoisted(() => ({ get: vi.fn(async () => []), post: vi.fn(async () => ({ id: 'new' })) }))
vi.mock('../../api', () => ({ api, apiUrl: (p) => p, mediaUrl: (p) => p, streamPost: vi.fn() }))

import RecipeBuilder from '../RecipeBuilder.vue'

const { typed, sent } = JSON.parse(readFileSync('../backend/tests/fixtures/editor_notes.json', 'utf8'))
const BOXES = { quantity: 'Quantity', unit: 'Unit', food: 'Ingredient', note: 'Note' }

test('a typed note is sent in the line and by itself', async () => {
  const w = mount(RecipeBuilder, { global: { plugins: [createPinia()], stubs: { 'router-link': true } } })
  await flushPromises()
  const press = async (text) => {
    await w.findAll('button').find((b) => b.text() === text).trigger('click')
    await flushPromises()
  }
  await w.get('input[placeholder="Recipe name"]').setValue('Noted')
  while (w.findAll('.ing-row').length < typed.length) await press('＋ Add ingredient')
  for (const [i, row] of typed.entries()) {
    for (const [field, label] of Object.entries(BOXES)) {
      const box = w.findAll('.ing-row')[i].get(`[aria-label="${label}"]`)
      await (box.element.tagName === 'INPUT' ? box : box.get('input')).setValue(row[field])
    }
  }
  await press('Save recipe')
  const [, body] = api.post.mock.calls.find(([path]) => path === '/recipes')
  // As it goes over the wire.
  expect(JSON.parse(JSON.stringify(body.ingredients))).toEqual(sent)
  w.unmount()
})
