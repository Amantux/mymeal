import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'

import ChatAssistant from '../ChatAssistant.vue'
import { useUI } from '../../stores/ui'

const get = vi.fn()
const post = vi.fn()

vi.mock('../../api', () => ({
  api: {
    get: (...a) => get(...a),
    post: (...a) => post(...a),
    del: vi.fn(),
  },
  streamPost: vi.fn(),
}))

function statusResponses({ enabled = true, provider = 'claude', keyElsewhere = false } = {}) {
  get.mockImplementation(async (path) => {
    if (path === '/ai/chat-settings') return { stream: false }
    if (path === '/ai/status') return { enabled, provider, keyElsewhere }
    return {}
  })
}

function mountChat() {
  return mount(ChatAssistant, {
    global: {
      plugins: [createPinia()],
      stubs: { 'router-link': { template: '<a><slot/></a>' } },
    },
  })
}

async function flush() {
  for (let i = 0; i < 6; i++) await nextTick()
}

beforeEach(() => {
  setActivePinia(createPinia())
  get.mockReset()
  post.mockReset()
})

describe('ChatAssistant provider status', () => {
  it('says when the key is for another server, not that nothing is set up', async () => {
    statusResponses({ enabled: false, keyElsewhere: true })
    const wrapper = mountChat()
    await flushPromises()
    await wrapper.find('button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('for another server')
    expect(wrapper.text()).not.toContain('No AI provider is set up')
  })

  it('asks the status endpoint on mount', async () => {
    statusResponses()
    mountChat()
    await flush()

    expect(get).toHaveBeenCalledWith('/ai/status')
  })

  it('asks again each time the panel is opened', async () => {
    statusResponses()
    const wrapper = mountChat()
    await flush()
    const afterMount = get.mock.calls.filter((c) => c[0] === '/ai/status').length

    useUI().toggleAssistant()
    await flush()

    const afterOpen = get.mock.calls.filter((c) => c[0] === '/ai/status').length
    expect(afterOpen).toBe(afterMount + 1)
    wrapper.unmount()
  })

  it('stays optimistic when the status call fails', async () => {
    get.mockImplementation(async (path) => {
      if (path === '/ai/status') throw new Error('offline')
      return { stream: false }
    })
    const wrapper = mountChat()
    await flush()

    // A slow or failing status probe must not lock a working chat.
    expect(wrapper.html()).not.toContain('No AI provider is set up yet')
  })
})

describe('ChatAssistant mid-chat provider loss', () => {
  async function sendAndFail(status) {
    statusResponses({ enabled: true })
    const err = new Error('no provider configured')
    err.status = status
    post.mockRejectedValue(err)

    const wrapper = mountChat()
    await flush()
    useUI().toggleAssistant()
    await flush()

    await wrapper.vm.send('what can I cook?')
    await flush()
    return wrapper
  }

  it('flips back to the setup state on a 503', async () => {
    const wrapper = await sendAndFail(503)

    expect(wrapper.html()).toContain('No AI provider is set up yet')
  })

  it('pops the orphaned user message on a 503', async () => {
    const wrapper = await sendAndFail(503)

    expect(wrapper.html()).not.toContain('what can I cook?')
  })

  it('keeps the message and shows an error bubble for other failures', async () => {
    const wrapper = await sendAndFail(500)

    expect(wrapper.html()).toContain('what can I cook?')
    expect(wrapper.html()).toContain('no provider configured')
  })
})

describe('the panel can always be dismissed', () => {
  // At <=560px the panel is a full-viewport sheet at z-index 80 while the FAB
  // that opens it sits at 60 — so on a phone the FAB is physically covered and
  // cannot close it. Verified empirically before this fix: elementFromPoint at
  // the FAB returned the panel's Send button and a real click timed out,
  // leaving a page reload as the only escape. These two controls are the exit.
  it('offers a header close button even with no messages', async () => {
    statusResponses()
    const pinia = createPinia()
    setActivePinia(pinia)
    const w = mount(ChatAssistant, {
      global: { plugins: [pinia], stubs: { 'router-link': { template: '<a><slot/></a>' } } },
    })
    useUI().assistantOpen = true
    await flush()

    const close = w.find('.pclose')

    expect(close.exists()).toBe(true)
    expect(close.attributes('aria-label')).toBe('Close assistant')
    await close.trigger('click')
    expect(useUI().assistantOpen).toBe(false)
    w.unmount()
  })

  it('closes on Escape', async () => {
    statusResponses()
    const pinia = createPinia()
    setActivePinia(pinia)
    const w = mount(ChatAssistant, {
      global: { plugins: [pinia], stubs: { 'router-link': { template: '<a><slot/></a>' } } },
    })
    useUI().assistantOpen = true
    await flush()

    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flush()

    expect(useUI().assistantOpen).toBe(false)
    w.unmount()
  })
})
