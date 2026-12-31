// A key goes only to the server it was entered for, and the page says so before Save.
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'

const OPENAI = 'https://api.openai.com'
const conn = (c) => ({ baseUrl: '', model: 'm', modelSaved: true, modelNotice: null, ...c })
const saved = {
  provider: 'openai',
  connections: {
    openai: conn({ apiKeySet: true, keyServers: [OPENAI], defaultServer: OPENAI }),
    ollama: conn({ baseUrl: 'http://box-a:11434', apiKeySet: false, keyServers: [], defaultServer: 'http://localhost:11434' }),
    claude: conn({ apiKeySet: true, keyServers: ['https://api.anthropic.com'], defaultServer: 'https://api.anthropic.com' }),
  },
}
const area = (a) => ({ provider: '', model: '', baseUrl: '', apiKeySet: false, keyServers: [], modelNotice: null, ...a })
let jobs
vi.mock('../../api', () => ({
  api: {
    get: async (p) => {
      if (p === '/ai/settings') return saved
      if (p === '/ai/job-settings') return jobs
      if (p === '/ai/providers') return { providers: [] }
      throw new Error('not needed here')
    },
    post: async () => ({ models: [] }), put: vi.fn(),
  },
}))
import Settings from '../Settings.vue'

let w
async function open(enrich = {}) {
  jobs = { enrich: area(enrich), organize: area() }
  w = mount(Settings, { global: { plugins: [createPinia()] } })
  await flushPromises()
}
beforeEach(() => vi.useFakeTimers())
afterEach(() => { w.unmount(); vi.useRealTimers() })
const notes = () => w.findAll('.key-note').map((n) => n.text())
const url = () => w.find('input[placeholder="https://api.openai.com/v1"]')

test('another address says the saved key is not sent there', async () => {
  await open()
  expect(notes()).toEqual([])
  await url().setValue('http://192.168.1.20:4000/v1')
  expect(notes()).toEqual([`The API key is for ${OPENAI} and is not sent to http://192.168.1.20:4000. Enter the key for this server if it needs one.`])
  await w.find('input[type="password"]').setValue('typed')
  expect(notes()).toEqual([])
  await w.find('input[type="password"]').setValue('')
  for (const same of ['https://API.openai.com:443/v1', 'localhost:11434', 'half typed']) {
    await url().setValue(same)
    expect(notes()).toEqual([])
  }
})

test.each([
  ['chat\'s key at its own address', { provider: 'openai', baseUrl: 'http://box-b/v1' }, 'http://box-b'],
  ['its own key after a move', { provider: 'ollama', apiKeySet: true, keyServers: ['http://box-b'] }, 'http://box-a:11434'],
  ['its own key where it belongs', { provider: 'openai', baseUrl: 'http://box-b/v1', apiKeySet: true, keyServers: ['http://box-b'] }, null],
  ['a server without any key', { provider: 'ollama', baseUrl: 'http://box-b' }, null],
  ['the same as chat', {}, null],
  ['the same as chat, with a key left over', { apiKeySet: true, keyServers: ['http://box-b'] }, null],
  ['Claude, with an address left over', { provider: 'claude', baseUrl: 'http://box-b' }, null],
  ['its own key elsewhere, but chat has one', { provider: 'claude', baseUrl: 'http://box-b', apiKeySet: true, keyServers: ['http://box-b'] }, null],
])('a task: %s', async (_, enrich, to) => {
  await open(enrich)
  expect(notes()).toHaveLength(to ? 1 : 0)
  if (to) expect(notes()[0]).toContain(`is not sent to ${to}.`)
})

test('a task on a provider whose own key is for elsewhere, without an address', async () => {
  saved.connections.openai.baseUrl = 'http://box-c/v1'
  await open({ provider: 'openai' })
  saved.connections.openai.baseUrl = ''
  expect(notes().at(-1)).toContain('is not sent to http://box-c.')
})

test('a Claude task has no address box, as Claude has no address of its own', async () => {
  await open({ provider: 'claude' })
  const boxes = () => w.findAll('.job-row').filter((r) => r.find('input[type="password"]').exists())
  expect(boxes()).toHaveLength(1)
  expect(boxes()[0].findAll('input')).toHaveLength(1)
})
