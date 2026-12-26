import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

import ShoppingList from '../ShoppingList.vue'

const items = [
  { id: 'a', display: 'vegan butter', quantity: 50, unit: 'g', checked: false, aisle: '' },
  { id: 'b', display: 'eggs', quantity: 6, unit: '', checked: false, aisle: '' },
  { id: 'c', display: 'salt', quantity: 0, unit: '', checked: false, aisle: '' },
]

vi.mock('../../api', () => ({
  api: {
    get: async () => ({ items: [{ id: 'l1', name: 'Shopping List', items }] }),
    post: async () => ({ id: 'l1' }), put: vi.fn(), del: vi.fn(),
  },
}))

let wrapper
beforeEach(() => setActivePinia(createPinia()))
afterEach(() => wrapper?.unmount())

it('puts a space between the amount and the food', async () => {
  wrapper = mount(ShoppingList, {
    global: { stubs: { 'router-link': { template: '<a><slot/></a>' } } },
  })
  await flushPromises()
  await wrapper.findAll('button').find((b) => /new list/i.test(b.text())).trigger('click')
  await flushPromises()

  // Not text() of the row: jsdom does not fold the white space a browser does.
  const rows = wrapper.findAll('label.row > span')
    .map((row) => row.element.textContent.replace(/\s+/g, ' ').trim())
  expect(rows).toEqual(['50 g vegan butter', '6 eggs', 'salt'])
})
