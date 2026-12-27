import { afterEach, describe, expect, test, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'

const put = vi.fn()
let modelNotice
const area = { provider: '', model: 'gpt-4o-mini', baseUrl: '', apiKeySet: false }
vi.mock('../../api', () => ({
  api: {
    get: async (p) => {
      if (p === '/ai/settings') {
        return { provider: 'openai',
          connections: { openai: { model: 'gpt-4o-mini', baseUrl: '', modelNotice } } }
      }
      if (p === '/ai/providers') return { providers: [] }
      if (p === '/ai/job-settings') {
        return { enrich: { ...area, modelNotice }, organize: { ...area, modelNotice: null } }
      }
      throw new Error('not needed here')
    },
    post: async () => ({ models: [] }),
    put: (...a) => put(...a),
  },
}))

import Settings from '../Settings.vue'

let w
async function open(notice) {
  modelNotice = notice
  w = mount(Settings, { attachTo: document.body, global: { plugins: [createPinia()] } })
  await flushPromises()
  return w.findAll('.model-notice')
}
afterEach(() => w.unmount())

describe('a saved model that is being shut down', () => {
  const notice = { text: "OpenAI's shutdown date for gpt-4o-mini is 14 January 2027.", use: 'gpt-6-luna' }

  test('one tap fills the box of its own line, and does not save', async () => {
    const lines = await open(notice)
    expect(lines).toHaveLength(2)
    for (const line of lines) expect(line.text()).toContain('14 January 2027')
    const chat = w.find('input[list="model-options"]')
    const task = w.find('input[placeholder="model (optional)"]')

    await lines[0].find('button').trigger('click')
    await flushPromises()
    expect(chat.element.value).toBe('gpt-6-luna')
    expect(task.element.value).toBe('gpt-4o-mini')
    expect(lines[0].text()).toBe('Now select Save to use gpt-6-luna.')
    expect(document.activeElement).toBe(lines[0].element)

    await lines[1].find('button').trigger('click')
    expect(task.element.value).toBe('gpt-6-luna')
    expect(put).not.toHaveBeenCalled()
  })

  test('it goes away while the box or the address differs from what is saved', async () => {
    await open(notice)
    const lines = () => w.findAll('.model-notice').length
    const [chat, url, task] = ['input[list="model-options"]',
      'input[placeholder="https://api.openai.com/v1"]', 'input[placeholder="model (optional)"]'].map((s) => w.find(s))
    await chat.setValue('gpt-5.5')
    expect(lines()).toBe(1)
    await chat.setValue('gpt-4o-mini')
    await url.setValue('http://10.0.0.5:4000/v1')
    expect(lines()).toBe(1)
    await url.setValue('')
    expect(lines()).toBe(2)
    await task.setValue('')
    expect(lines()).toBe(1)
  })

  test('it goes away with another provider', async () => {
    await open(notice)
    const selects = w.findAll('select')
    await selects[0].setValue('claude')
    expect(w.findAll('.model-notice')).toHaveLength(1)
    await selects[1].setValue('claude')
    expect(w.findAll('.model-notice')).toHaveLength(0)
  })

  test('it is back with the provider, also after its button was used', async () => {
    const [line] = await open(notice)
    await line.find('button').trigger('click')
    const provider = w.find('select')
    await provider.setValue('claude')
    await provider.setValue('openai')
    expect(w.find('input[list="model-options"]').element.value).toBe('gpt-4o-mini')
    expect(w.find('.model-notice').text()).toContain('14 January 2027')
  })

  test('a model that stays has none', async () => {
    expect(await open(null)).toHaveLength(0)
  })
})
