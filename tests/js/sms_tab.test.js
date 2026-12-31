// The Texts tab on a page like Frappe CRM's, with its server and socket made up here.
import * as fc from 'fast-check'
import { beforeAll, expect, test, vi } from 'vitest'

const API = '/api/method/adm_crm.sms.api.'
const METHODS = { get_thread: 'GET', send: 'POST', upload_file: 'POST' }
const PAGES = { leads: 'CRM Lead', deals: 'CRM Deal' }

const digits = (count) => fc.string({ unit: fc.constantFrom(...'0123456789'), minLength: count, maxLength: count })
const usNumber = digits(10).map((number) => `+1${number}`)
const numberAbroad = digits(8).map((number) => `+55119${number}`)
const words = fc.string({ unit: fc.constantFrom(...'abc XYZé<>&"\'/'), minLength: 1, maxLength: 20 }).map((text) => `${text}.`)
const kind = fc.constantFrom('leads', 'deals')
const picture = fc.constantFrom('png', 'jpg', 'JPEG', 'gif', 'webp', 'pdf', 'mp4')
const message = fc.record({
  direction: fc.constantFrom('Incoming', 'Outgoing'),
  body: fc.option(words, { nil: '' }),
  status: fc.constantFrom('Received', 'Queued', 'Sent', 'Delivered', 'Undelivered', 'Failed'),
  sent_on: fc.tuple(fc.integer({ min: 10, max: 28 }), fc.integer({ min: 10, max: 59 })).map(([day, minute]) => `2026-01-${day} 14:${minute}:09`),
  from_number: fc.oneof(usNumber, numberAbroad),
  sent_by_name: fc.option(words),
  error_code: fc.option(digits(5)),
  error_message: fc.option(words),
  media: fc.array(fc.tuple(words, picture), { maxLength: 2 }).map((files) =>
    files.map(([name, extension], index) => ({ file_name: name, file_url: `/private/files/${index}.${extension}` })),
  ),
})
const thread = fc.record({
  enabled: fc.constant(true),
  from_number: usNumber,
  to_number: usNumber,
  opted_out: fc.constant(false),
  saved_replies: fc.uniqueArray(fc.record({ title: words, body: words }), { maxLength: 3, selector: (reply) => reply.title }),
  messages: fc.array(message, { maxLength: 4 }),
})

let server, socket
let visits = 0

/** Answers the tab's requests from `server`. */
async function fetchFromServer(url, options) {
  const [path, query] = url.split('?')
  const name = path.replace(API, '').replace('/api/method/', '')
  const isForm = options.body instanceof FormData
  const call = { path, token: options.headers['X-Frappe-CSRF-Token'] }
  if (query !== undefined) call.args = Object.fromEntries(new URLSearchParams(query))
  else call.args = isForm ? Object.fromEntries(options.body) : JSON.parse(options.body)
  server.calls.push(call)
  // Frappe reads JSON only when it is told that it is JSON, and a form only when it is not.
  const readable = options.method === 'GET' || (options.headers['Content-Type'] === 'application/json') === !isForm
  if (options.method !== METHODS[name] || !readable) return { ok: false, json: async () => ({ exception: 'Not allowed' }) }
  if (server.waiting[name]) await server.waiting[name]
  const refused = server.refuses[name]
  if (refused) return { ok: false, json: async () => refused }
  if (name === 'get_thread') return { ok: true, json: async () => ({ message: server.threads[call.args.reference_name] }) }
  if (name === 'upload_file') return { ok: true, json: async () => ({ message: { file_url: `/private/files/${call.args.file.name}` } }) }
  return { ok: true, json: async () => ({ message: {} }) }
}

const escapeHtml = (text) => text.replace(/&/g, '&amp;').replace(/</g, '&lt;')
/** The ways Frappe says why it refused a request. */
const refusals = [
  (text) => ({ _server_messages: JSON.stringify([JSON.stringify({ message: `<b>${escapeHtml(text)}</b>` })]) }),
  (text) => ({ exception: text }),
  (text) => ({ exception: text, _server_messages: '[]' }),
  (text) => ({ exception: text, _server_messages: 'not JSON' }),
]
const refusal = fc.constantFrom(...refusals)
/** A phone number as people in the US write it. */
const shownNumber = (number) => number.replace(/^\+1(...)(...)(....)$/, '($1) $2-$3')
const calls = (name) => server.calls.filter((call) => call.path.endsWith(name))
/** Lets the page react to changes and answers. */
const settle = () => new Promise((resolve) => setTimeout(resolve, 0))
const find = (selector) => document.querySelector(selector)
const texts = (selector) => [...document.querySelectorAll(selector)].map((node) => node.textContent)
const tabs = () => document.querySelectorAll('[data-adm-sms-tab]')

/** Goes to a page of the CRM, which draws its tabs anew. */
async function visit(path) {
  window.history.pushState({}, '', path)
  find('#page').innerHTML = `
    <div role="tablist"><button role="tab" class="native">Activity</button><button role="tab">Emails</button></div>
    <div role="tabpanel" hidden></div><div role="tabpanel" id="shown"></div>`
  await settle()
}

/** Opens a record that was not opened before, with this thread, and returns its name. */
async function visitRecord(kind, thread) {
  const name = `REC ${++visits}`
  server.threads[name] = thread
  await visit(`/crm/${kind}/${encodeURIComponent(name)}`)
  return name
}

async function openTab(kind, thread) {
  const name = await visitRecord(kind, thread)
  tabs()[0].click()
  await settle()
  return name
}

function choosePicture(name) {
  const file = new File(['picture'], name, { type: 'image/png' })
  Object.defineProperty(find('input[type=file]'), 'files', { configurable: true, get: () => (server.cleared ? [] : [file]) })
  Object.defineProperty(find('input[type=file]'), 'value', { configurable: true, get: () => '', set: () => (server.cleared = true) })
}

const newServer = () => ({ threads: {}, calls: [], refuses: {}, waiting: {}, cleared: false })
/** A check that starts each generated case with a new server. */
const onNewServer = (check) => async (...values) => {
  server = newServer()
  socket.sent = []
  await check(...values)
}

beforeAll(async () => {
  document.body.innerHTML = '<div id="app"></div><div id="page"></div>'
  socket = { sent: [], heard: {}, emit: (...args) => socket.sent.push(args), on: (event, hear) => (socket.heard[event] = hear) }
  window.csrf_token = 'csrf'
  // jsdom draws nothing, so everything has no height.
  Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, value: 10 })
  vi.stubGlobal('fetch', fetchFromServer)
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
  server = newServer()
  await import('../../apps/adm_crm/adm_crm/public/js/sms_tab.js')
  vi.advanceTimersByTime(2000)
  // The CRM connects its socket after the page has loaded.
  find('#app').__vue_app__ = { config: { globalProperties: { $socket: socket } } }
  vi.advanceTimersByTime(2000)
})

// rule: R-tab-1
test('leads and deals have one Texts tab and other pages have none', () =>
  fc.assert(fc.asyncProperty(kind, fc.constantFrom('/crm/contacts/a', '/crm/leads', '/crm/leads/view/list', '/crm/dashboard', '/desk', '/desk/crm/leads/a'), onNewServer(async (kind, elsewhere) => {
    await visitRecord(kind, null)
    find('#shown').append('changed')
    await settle()
    expect(tabs().length).toBe(1)
    expect(find('[role=tablist]').lastChild).toBe(tabs()[0])
    expect(tabs()[0].className).toBe('native')
    await visit(elsewhere)
    expect(tabs().length).toBe(0)
    window.dispatchEvent(new CustomEvent('adm-sms:open'))
    await settle()
    expect([find('.adm-sms-panel'), server.calls]).toEqual([null, []])
  }))))

// rule: R-tab-2
test('the tab shows every text as written with its sender, status and error', () =>
  fc.assert(fc.asyncProperty(kind, thread, onNewServer(async (kind, thread) => {
    const name = await openTab(kind, thread)
    expect(calls('get_thread').map((call) => call.args)).toEqual([{ reference_doctype: PAGES[kind], reference_name: name }])
    expect(find('#shown .adm-sms-panel')).not.toBeNull()
    expect([find('textarea').value, document.activeElement === find('textarea')]).toEqual(['', false])
    const rows = [...document.querySelectorAll('.adm-sms-row')]
    expect(rows.length).toBe(thread.messages.length)
    expect(Boolean(find('.adm-sms-empty'))).toBe(!thread.messages.length)
    thread.messages.forEach((message, index) => {
      const row = rows[index]
      const outgoing = message.direction === 'Outgoing'
      const who = outgoing ? message.sent_by_name || 'CRM' : shownNumber(message.from_number)
      expect(row.classList.contains('adm-sms-out')).toBe(outgoing)
      expect(row.querySelector('.adm-sms-body')?.textContent || '').toBe(message.body)
      const meta = row.querySelector('.adm-sms-meta').textContent
      expect(meta.startsWith(`${who} · `) && meta.endsWith(` · ${message.status}`)).toBe(true)
      expect([meta.includes(` ${message.sent_on.slice(8, 10)}`), meta.includes(`:${message.sent_on.slice(14, 16)}`)]).toEqual([true, true])
      expect(Boolean(row.querySelector('.adm-sms-failed'))).toBe(['Failed', 'Undelivered'].includes(message.status))
      const error = row.querySelector('.adm-sms-error')?.textContent
      if (message.error_message) expect(error).toBe(message.error_message)
      else if (message.error_code) expect(error).toContain(message.error_code)
      else expect(error).toBeUndefined()
      const links = [...row.querySelectorAll('.adm-sms-media a')]
      expect(links.map((link) => link.getAttribute('href'))).toEqual(message.media.map((file) => file.file_url))
      links.forEach((link, index) => {
        const file = message.media[index]
        const image = link.querySelector('img')
        expect(Boolean(image)).toBe(!/(pdf|mp4)$/.test(file.file_url))
        expect(image ? [image.getAttribute('src'), image.alt] : link.textContent).toEqual(image ? [file.file_url, file.file_name] : file.file_name)
      })
    })
  }))))

// rule: R-tab-3
test('a text can be written only when it can be sent', () =>
  fc.assert(fc.asyncProperty(kind, thread, fc.boolean(), fc.boolean(), fc.boolean(), onNewServer(async (kind, thread, enabled, known, stopped) => {
    await openTab(kind, { ...thread, enabled, to_number: known ? thread.to_number : null, opted_out: known && stopped })
    expect(Boolean(find('textarea') && find('.adm-sms-send'))).toBe(enabled && known && !stopped)
    expect(texts('.adm-sms-note').length).toBe(1)
    if (enabled && known) expect(find('.adm-sms-note').textContent).toContain(shownNumber(thread.to_number))
  }))))

// rule: R-tab-4
test('sending texts what was written, with the picture, and clears it', () =>
  fc.assert(fc.asyncProperty(kind, thread, words, fc.option(fc.constantFrom('a.png', 'b.jpg')), fc.boolean(), onNewServer(async (kind, thread, text, picture, byKey) => {
    const name = await openTab(kind, thread)
    const record = { doctype: PAGES[kind], name }
    find('textarea').value = text
    if (picture) choosePicture(picture)
    let answer
    server.waiting.send = new Promise((resolve) => (answer = resolve))
    if (byKey) find('textarea').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true }))
    else find('.adm-sms-send').click()
    await settle()
    const inputs = [...document.querySelectorAll('.adm-sms-composer :is(textarea, select, input, button)')]
    expect(inputs.map((input) => input.disabled)).toEqual(inputs.map(() => true))
    expect(find('.adm-sms-status').textContent).not.toBe('')
    answer()
    await settle()
    const uploads = calls('upload_file').map(({ args }) => [args.file.name, args.is_private, args.doctype, args.docname])
    expect(uploads).toEqual(picture ? [[picture, '1', record.doctype, name]] : [])
    const file_url = picture ? `/private/files/${picture}` : null
    expect(calls('send').map(({ args }) => args)).toEqual([{ reference_doctype: record.doctype, reference_name: name, body: text, file_url }])
    expect(server.calls.every((call) => call.token === 'csrf')).toBe(true)
    expect([find('textarea').value, find('.adm-sms-status').textContent, server.cleared]).toEqual(['', '', Boolean(picture)])
    expect(inputs.some((input) => input.disabled)).toBe(false)
    expect(calls('get_thread').length).toBe(2)
  }))))

// rule: R-tab-5
test('a text that was not sent stays in the box with the reason', () =>
  fc.assert(fc.asyncProperty(kind, thread, words, words, fc.constantFrom('send', 'upload_file'), refusal, onNewServer(async (kind, thread, text, reason, refused, refusal) => {
    await openTab(kind, thread)
    find('textarea').value = text
    choosePicture('a.png')
    server.refuses[refused] = refusal(reason)
    find('.adm-sms-send').click()
    await settle()
    expect([find('textarea').value, find('.adm-sms-status').textContent, server.cleared]).toEqual([text, reason, false])
    expect(find('.adm-sms-send').disabled).toBe(false)
    expect(calls('send').length).toBe(refused === 'send' ? 1 : 0)
  }))))

// rule: R-tab-6
test('a new text shows at once and leaves the draft alone', () =>
  fc.assert(fc.asyncProperty(kind, thread, message, words, fc.boolean(), fc.integer({ min: 0, max: 2 }), onNewServer(async (kind, thread, message, draft, renumbered, failures) => {
    const name = await openTab(kind, thread)
    find('textarea').value = draft
    const [box, picture] = [find('textarea'), find('input[type=file]')]
    const number = renumbered ? '+15005550006' : thread.to_number
    server.threads[name] = { ...thread, to_number: number, messages: [...thread.messages, message] }
    server.refuses.get_thread = refusals[0]('offline')
    for (let failure = 0; failure < failures; failure++) {
      socket.heard.adm_sms()
      await settle()
    }
    expect(texts('.adm-sms-refresh-error')).toEqual(failures ? ['offline'] : [])
    expect([find('textarea').value, document.querySelectorAll('.adm-sms-row').length]).toEqual([draft, thread.messages.length])
    server.refuses = {}
    socket.heard.adm_sms()
    await settle()
    expect(texts('.adm-sms-refresh-error')).toEqual([])
    expect([find('textarea').value, document.querySelectorAll('.adm-sms-row').length]).toEqual([draft, thread.messages.length + 1])
    expect(find('.adm-sms-note').textContent).toContain(shownNumber(number))
    // What is being written, and the chosen picture, are not drawn anew.
    expect([find('textarea') === box, find('input[type=file]') === picture]).toEqual([number === thread.to_number, true])
  }))))

// rule: R-tab-6
test('a thread that cannot be loaded shows why, once', () =>
  fc.assert(fc.asyncProperty(kind, words, fc.integer({ min: 0, max: 3 }), refusal, onNewServer(async (kind, reason, times, refusal) => {
    server.refuses.get_thread = refusal(reason)
    await openTab(kind, null)
    for (let again = 0; again < times; again++) {
      socket.heard.adm_sms()
      await settle()
    }
    expect(texts('.adm-sms-panel > *')).toEqual([reason])
  }))))

// rule: R-tab-7
test('an answer for a record that was left is not shown', () =>
  fc.assert(fc.asyncProperty(kind, kind, thread, thread, fc.boolean(), onNewServer(async (before, after, left, shown, fails) => {
    let answer
    server.waiting.get_thread = new Promise((resolve) => (answer = resolve))
    await openTab(before, { ...left, messages: [{ direction: 'Incoming', body: 'of the first', media: [] }] })
    delete server.waiting.get_thread
    await openTab(after, shown)
    if (fails) server.refuses.get_thread = refusals[0]('left')
    answer()
    await settle()
    expect(find('.adm-sms-error[role=alert]')).toBeNull()
    expect(texts('.adm-sms-body')).toEqual(shown.messages.map((message) => message.body).filter(Boolean))
    expect(document.querySelectorAll('.adm-sms-panel').length).toBe(1)
  }))))

// rule: R-tab-7
test('an answer for a tab that was closed is not shown', () =>
  fc.assert(fc.asyncProperty(kind, thread, fc.boolean(), onNewServer(async (kind, thread, fails) => {
    let answer
    server.waiting.get_thread = new Promise((resolve) => (answer = resolve))
    await openTab(kind, thread)
    find('.native').click()
    if (fails) server.refuses.get_thread = refusals[0]('left')
    answer()
    await settle()
    expect(find('.adm-sms-panel')).toBeNull()
  }))))

// rule: R-tab-4
test('only Enter with Ctrl or Command sends from the keyboard', () =>
  fc.assert(fc.asyncProperty(kind, thread, words, fc.constantFrom('Enter', 'a', 'Tab'), fc.boolean(), fc.boolean(), onNewServer(async (kind, thread, text, key, ctrlKey, metaKey) => {
    await openTab(kind, thread)
    find('textarea').value = text
    find('textarea').dispatchEvent(new KeyboardEvent('keydown', { key, ctrlKey, metaKey }))
    await settle()
    expect(calls('send').length).toBe(Number(key === 'Enter' && (ctrlKey || metaKey)))
  }))))

// rule: R-tab-8
test('a saved reply is added to the draft', () =>
  fc.assert(fc.asyncProperty(kind, thread, fc.option(words, { nil: '' }), fc.record({ title: words, body: words }), onNewServer(async (kind, thread, draft, reply) => {
    await openTab(kind, { ...thread, saved_replies: [reply] })
    const select = find('select')
    expect(select.value).toBe('')
    select.dispatchEvent(new Event('change'))
    expect(find('textarea').value).toBe('')
    expect([...select.options].map((option) => option.textContent)).toContain(reply.title)
    find('textarea').value = draft
    select.value = reply.body
    select.dispatchEvent(new Event('change'))
    expect(find('textarea').value.split('\n')).toEqual(draft ? [draft, reply.body] : [reply.body])
    expect([select.value, document.activeElement]).toEqual(['', find('textarea')])
  }))))

// rule: R-tab-9
test('the page follows the texts of the record it shows and of no other', () =>
  fc.assert(fc.asyncProperty(fc.array(kind, { minLength: 2, maxLength: 4 }), thread, onNewServer(async (kinds, thread) => {
    const records = []
    for (const kind of kinds) records.push([PAGES[kind], await visitRecord(kind, thread)])
    const followed = new Set()
    for (const [event, doctype, name] of socket.sent) {
      if (event === 'doc_subscribe') followed.add(`${doctype} ${name}`)
      if (event === 'doc_unsubscribe') followed.delete(`${doctype} ${name}`)
    }
    expect([...followed]).toEqual([records.at(-1).join(' ')])
    socket.heard.adm_sms()
    await settle()
    expect(server.calls).toEqual([])
  }))))

// rule: R-tab-10
test('the Text button opens the box to write in and another tab closes it', () =>
  fc.assert(fc.asyncProperty(kind, thread, fc.integer({ min: 1, max: 3 }), onNewServer(async (kind, thread, times) => {
    await visitRecord(kind, thread)
    for (let press = 0; press < times; press++) {
      window.dispatchEvent(new CustomEvent('adm-sms:open'))
      await settle()
    }
    expect(document.querySelectorAll('.adm-sms-panel').length).toBe(1)
    expect(document.activeElement).toBe(find('textarea'))
    expect(tabs()[0].getAttribute('aria-pressed')).toBe('true')
    find('.native').click()
    expect([find('.adm-sms-panel'), tabs()[0].getAttribute('aria-pressed')]).toEqual([null, 'false'])
    expect(tabs()[0].classList.contains('adm-sms-tab-active')).toBe(false)
  }))))
