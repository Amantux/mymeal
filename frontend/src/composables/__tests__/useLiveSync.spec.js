import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('../../api', () => ({ api: { get: vi.fn() } }))

import { api } from '../../api'
import { useAuth } from '../../stores/auth'
import { useUI } from '../../stores/ui'
import { useLiveSync } from '../useLiveSync'

const settle = () => vi.advanceTimersByTimeAsync(0)
const poll = () => vi.advanceTimersByTimeAsync(12000)

describe('useLiveSync', () => {
  let ui, auth, app, server, hidden

  beforeEach(() => {
    vi.useFakeTimers()
    setActivePinia(createPinia())
    ui = useUI()
    auth = useAuth()
    server = 'a'
    hidden = false
    vi.spyOn(document, 'hidden', 'get').mockImplementation(() => hidden)
    api.get.mockReset().mockImplementation(async () => {
      if (!server) throw new Error('offline')
      return { v: server }
    })
    // As in the app: mounted first, signed in only later.
    app = mount({ setup: () => useLiveSync(), template: '<i />' })
  })

  afterEach(() => {
    app.unmount()
    vi.restoreAllMocks()
    vi.useRealTimers()
  })

  it('asks nothing while nobody is signed in', async () => {
    await poll()
    expect(api.get).not.toHaveBeenCalled()
  })

  it('asks the moment somebody is, before a page can load its data', () => {
    auth.user = { id: 'u' }
    expect(api.get).toHaveBeenCalledWith('/ha/version')
  })

  it('notices a change before the first interval', async () => {
    auth.user = { id: 'u' }
    await settle()
    server = 'b'
    expect(ui.dataVersion).toBe(0)
    await poll()
    expect(ui.dataVersion).toBe(1)
    await poll()
    expect(ui.dataVersion).toBe(1)
  })

  it('refreshes once when the first answer never came', async () => {
    server = null
    auth.user = { id: 'u' }
    await settle()
    server = 'b'
    await poll()
    await poll()
    expect(ui.dataVersion).toBe(1)
  })

  it('has a starting value in a tab opened in the background', async () => {
    hidden = true
    auth.user = { id: 'u' }
    await settle()
    server = 'b'
    await poll()
    expect(api.get).toHaveBeenCalledTimes(1)
    hidden = false
    document.dispatchEvent(new Event('visibilitychange'))
    await settle()
    expect(ui.dataVersion).toBe(1)
  })
})
