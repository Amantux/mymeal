// Looking at another provider and back must not lose what is saved (#120).
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'

const LAN = 'http://192.168.1.20:4000/v1'
const put = vi.fn()
const saved = {
  provider: 'openai',
  connections: {
    openai: { baseUrl: LAN, model: 'my-model', apiKeySet: true, modelNotice: null },
    ollama: { baseUrl: 'http://192.168.1.9:11434', model: 'qwen3', apiKeySet: false, modelNotice: null },
    claude: { baseUrl: '', model: 'a-default', apiKeySet: false, modelNotice: null },
  },
}
vi.mock('../../api', () => ({
  api: {
    get: async (p) => {
      if (p === '/ai/settings') return saved
      if (p === '/ai/providers') return { providers: [] }
      throw new Error('not needed here')
    },
    post: async () => ({ models: [] }),
    put: (...a) => put(...a),
  },
}))

import Settings from '../Settings.vue'

let w
beforeEach(async () => {
  put.mockReset().mockResolvedValue(saved)
  w = mount(Settings, { global: { plugins: [createPinia()] } })
  await flushPromises()
})
afterEach(() => w.unmount())

const choose = (p) => w.find('select').setValue(p)
const model = () => w.find('input[list="model-options"]')
const url = () => w.find('input[placeholder="https://api.openai.com/v1"]')
async function save() {
  await w.find('form.ai-form').trigger('submit')
  await flushPromises()
  return put.mock.calls.at(-1)
}

test.each(['claude', ''])('away to "%s" and back shows and keeps what is saved', async (other) => {
  await choose(other)
  await choose('openai')
  expect([url().element.value, model().element.value]).toEqual([LAN, 'my-model'])
  expect(w.find('input[type="password"]').attributes('placeholder')).toContain('saved')
  expect(await save()).toEqual(['/ai/settings', { provider: 'openai' }])
})

test('another provider shows its own values, and Save leaves them alone', async () => {
  await model().setValue('typed for openai')
  await choose('ollama')
  expect(model().element.value).toBe('qwen3')
  expect(await save()).toEqual(['/ai/settings', { provider: 'ollama' }])
})

test('what was changed is sent, also when it was emptied', async () => {
  await model().setValue('')
  expect((await save())[1]).toEqual({ provider: 'openai', model: '' })
  await model().setValue('gpt-6-luna')
  expect((await save())[1]).toEqual({ provider: 'openai', model: 'gpt-6-luna' })
  await url().setValue('')
  expect((await save())[1]).toEqual({ provider: 'openai', baseUrl: '', model: 'my-model' })
})

test('a key can be cleared only for the provider in use, since clearing selects it', async () => {
  const clear = () => w.findAll('button').filter((b) => b.text() === 'Clear saved key')
  expect(clear()).toHaveLength(1)
  saved.connections.ollama.apiKeySet = true
  await choose('ollama')
  expect(clear()).toHaveLength(0)
})
