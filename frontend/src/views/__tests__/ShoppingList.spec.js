import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

import ShoppingList from '../ShoppingList.vue'
import { useUI } from '../../stores/ui'

const get = vi.fn()

vi.mock('../../api', () => ({
  api: { get: (...a) => get(...a), post: vi.fn(), put: vi.fn(), del: vi.fn() },
}))

const list = (...names) => ({
  items: [{ id: 'l1', name: 'Shopping List', items: names.map((n, i) => ({
    id: `i${i}`, name: n, display: n, checked: false, aisle: '',
  })) }],
})

let wrapper
function open() {
  wrapper = mount(ShoppingList, {
    global: { stubs: { 'router-link': { template: '<a><slot/></a>' } } },
  })
  return flushPromises()
}

beforeEach(() => {
  setActivePinia(createPinia())
  get.mockReset()
})
afterEach(() => wrapper?.unmount())

describe('opening the Shopping page', () => {
  it('loads the lists and shows what is on them', async () => {
    get.mockResolvedValue(list('flour', 'eggs'))
    await open()

    expect(get).toHaveBeenCalledWith('/shopping-lists')
    expect(wrapper.text()).toContain('flour')
    expect(wrapper.text()).toContain('eggs')
    expect(wrapper.text()).not.toContain('No shopping lists')
  })

  it('says that loading failed, not that there are no lists', async () => {
    get.mockRejectedValue(new Error('The server is not answering.'))
    await open()

    expect(wrapper.text()).toContain('The server is not answering.')
    expect(wrapper.text()).not.toContain('No shopping lists')
  })

  it('follows a change made somewhere else', async () => {
    get.mockResolvedValue(list('flour'))
    await open()
    get.mockResolvedValue(list('flour', 'milk'))
    useUI().dataChanged()
    await flushPromises()

    expect(wrapper.text()).toContain('milk')
  })
})
