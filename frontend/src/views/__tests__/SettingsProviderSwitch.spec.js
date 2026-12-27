// Looking at another provider and back must not lose what is saved (#120).
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'

const LAN = 'http://192.168.1.20:4000/v1'
const put = vi.fn()
const post = vi.fn()
let broken, found
const saved = {
  provider: 'openai',
  connections: {
    openai: { baseUrl: LAN, model: 'my-model', modelSaved: true, apiKeySet: true, modelNotice: null },
    ollama: { baseUrl: 'http://192.168.1.9:11434', model: 'qwen3', modelSaved: true, apiKeySet: false, modelNotice: null },
    claude: { baseUrl: '', model: 'a-default', modelSaved: false, apiKeySet: false, modelNotice: null },
  },
}
vi.mock('../../api', () => ({
  api: {
    get: async (p) => {
      if (broken) throw new Error('no connection')
      if (p === '/ai/settings') return saved
      if (p === '/ai/discover-ollama') return found
      if (p === '/ai/providers') return { providers: [] }
      throw new Error('not needed here')
    },
    post: (...a) => post(...a),
    put: (...a) => put(...a),
  },
}))

import Settings from '../Settings.vue'
import { useUI } from '../../stores/ui'

let w
beforeEach(async () => {
  vi.useFakeTimers()
  broken = false
  put.mockReset().mockResolvedValue(saved)
  post.mockReset().mockResolvedValue({ models: [] })
  w = mount(Settings, { global: { plugins: [createPinia()] } })
  await flushPromises()
})
afterEach(() => { w.unmount(); vi.useRealTimers() })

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

const own = (change) => ({ ...saved,
  connections: { ...saved.connections, openai: { ...saved.connections.openai, ...change } } })
const key = () => w.find('input[type="password"]')
const button = (text) => w.findAll('button').find((b) => b.text() === text)
async function reopen(answer) {              // the page, opened on other saved values
  put.mockResolvedValue(answer)
  await save()
}
async function probed() {
  await vi.advanceTimersByTimeAsync(600)
  return post.mock.calls.at(-1)
}

// The page may be older than what is saved: another tab has moved to another server.
test('a typed key goes with the address on screen', async () => {
  await key().setValue('k-new')
  await button('List models').trigger('click')
  expect(post.mock.calls.at(-1)).toEqual(['/ai/models', { provider: 'openai', baseUrl: LAN, apiKey: 'k-new' }])
  expect(await save()).toEqual(['/ai/settings',
    { provider: 'openai', baseUrl: LAN, model: 'my-model', apiKey: 'k-new' }])
  await reopen(own({ model: 'gpt-4o-mini', modelSaved: false }))      // a default stays out
  await key().setValue('k-new')
  expect((await save())[1]).toEqual({ provider: 'openai', baseUrl: LAN, apiKey: 'k-new' })
})

test('a saved key goes with the saved address, not with the one an old page shows', async () => {
  await choose('claude')
  await choose('openai')
  expect(await probed()).toEqual(['/ai/models', { provider: 'openai' }])
  await button('List models').trigger('click')
  expect(post.mock.calls.at(-1)).toEqual(['/ai/models', { provider: 'openai' }])
  await url().setValue('http://192.168.1.40/v1')
  expect((await probed())[1]).toEqual({ provider: 'openai', baseUrl: 'http://192.168.1.40/v1' })
})

test('a new address takes a default along only when it was typed', async () => {
  const fresh = own({ baseUrl: '', model: 'gpt-6-luna', modelSaved: false })
  await reopen(fresh)
  await url().setValue(LAN)
  expect((await save())[1]).toEqual({ provider: 'openai', baseUrl: LAN })
  await url().setValue(LAN)
  await model().setValue('gpt-6-luna')
  expect((await save())[1]).toEqual({ provider: 'openai', baseUrl: LAN, model: 'gpt-6-luna' })
  // And on the way back from one's own server.
  await reopen(own({ model: 'gpt-4o-mini', modelSaved: false }))
  await url().setValue('')
  expect((await save())[1]).toEqual({ provider: 'openai', baseUrl: '' })
})

test.each([
  ['a default the server lacks', { model: 'llama3.1', modelSaved: false }, ['qwen3', 'phi4'], 'qwen3'],
  ['a default the server has', { model: 'llama3.1', modelSaved: false }, ['phi4', 'llama3.1:latest'], 'llama3.1'],
  ['a saved model', { model: 'my-own', modelSaved: true }, ['qwen3'], 'my-own'],
])('Find Ollama and %s', async (_, ollama, models, want) => {
  await reopen({ ...saved, connections: { ...saved.connections,
    ollama: { baseUrl: 'http://localhost:11434', apiKeySet: false, ...ollama } } })
  found = { found: true, host: 'http://192.168.1.7:11434', models }
  await choose('ollama')
  await button('Find Ollama').trigger('click')
  await flushPromises()
  expect(model().element.value).toBe(want)
  const sent = (await save())[1]
  expect(sent.baseUrl).toBe('http://192.168.1.7:11434')
  expect(sent.model).toBe(want === 'llama3.1' ? undefined : want)
})

test('after a save the page goes on from its answer, also when it cannot reload', async () => {
  put.mockResolvedValue(own({ baseUrl: 'http://192.168.1.30/v1', model: 'other' }))
  broken = true
  await url().setValue('http://192.168.1.30/v1')
  await key().setValue('k-new')
  const error = vi.spyOn(useUI(), 'error')
  await save()
  expect(error).not.toHaveBeenCalled()
  expect([url().element.value, model().element.value, key().element.value])
    .toEqual(['http://192.168.1.30/v1', 'other', ''])
  expect((await save())[1]).toEqual({ provider: 'openai' })
})
