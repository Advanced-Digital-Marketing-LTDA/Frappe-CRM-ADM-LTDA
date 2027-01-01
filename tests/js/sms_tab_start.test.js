// How the Texts tab starts on a page whose socket connects later.
import * as fc from 'fast-check'
import { beforeEach, expect, test, vi } from 'vitest'

const Observer = window.MutationObserver
let observers = []

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
  // Each start leaves an observer on the page, which the next one must not meet.
  window.MutationObserver = class extends Observer {
    constructor(react) {
      super(react)
      observers.push(this)
    }
  }
})

// rule: R-tab-9
test('a record that was open before the socket connected is followed, once', () =>
  fc.assert(
    fc.asyncProperty(
      fc.constantFrom('leads', 'deals'),
      fc.stringMatching(/^[A-Z]{1,5}-\d{1,5}$/),
      fc.integer({ min: 0, max: 5000 }),
      fc.boolean(),
      async (kind, name, delay, vueFirst) => {
        for (const observer of observers.splice(0)) observer.disconnect()
        vi.clearAllTimers()
        vi.resetModules()
        window.history.pushState({}, '', `/crm/${kind}/${name}`)
        document.body.innerHTML = '<div id="app"></div><div role="tablist"><button role="tab">Activity</button></div>'
        const app = document.querySelector('#app')
        if (vueFirst) app.__vue_app__ = { config: {} }
        const socket = { on: vi.fn(), emit: vi.fn() }
        await import('../../apps/adm_crm/adm_crm/public/js/sms_tab.js')
        expect(document.querySelectorAll('[data-adm-sms-tab]').length).toBe(1)
        vi.advanceTimersByTime(delay)
        expect(socket.emit).not.toHaveBeenCalled()
        app.__vue_app__ = { config: { globalProperties: { $socket: socket } } }
        vi.advanceTimersByTime(5000)
        expect(socket.on.mock.calls.map(([event]) => event)).toEqual(['adm_sms'])
        expect(socket.emit.mock.calls).toEqual([['doc_subscribe', kind === 'leads' ? 'CRM Lead' : 'CRM Deal', name]])
      },
    ),
  ))
