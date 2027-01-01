// The buttons and notices of the GoHighLevel Import screen, on a form made up here.
import * as fc from 'fast-check'
import { beforeAll, expect, test, vi } from 'vitest'

const START = 'adm_crm.adm_crm.doctype.gohighlevel_import.gohighlevel_import.start'
const status = fc.constantFrom('', 'Queued', 'Running', 'Finished', 'Failed')
const startedOn = fc.option(fc.constantFrom('2026-01-31 14:05:09', '2026-01-31 14:05:09.123456'))
const flag = fc.constantFrom(0, 1)

let screen, frappe

/** Shows the form of these settings and returns its buttons, its notice and what is done with it. */
function show(doc, { active = false, dirty = false, agrees = true } = {}) {
  const form = { buttons: {}, notice: '', done: [], asked: [] }
  frappe.confirm = (question, onYes) => {
    form.asked.push(question)
    if (agrees) onYes()
  }
  frappe.call = async (request) => form.done.push(['start', request.method, request.args])
  frappe.set_route = (...route) => form.done.push(['open', ...route])
  screen.refresh({
    doc: { ...doc, __onload: { active } },
    set_intro: (text) => (form.notice = text),
    add_custom_button: (label, click) => {
      form.buttons[label] = click
      return { addClass() {} }
    },
    is_dirty: () => dirty,
    save: async () => form.done.push(['save']),
    reload_doc: async () => form.done.push(['reload']),
  })
  return form
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 0))

beforeAll(async () => {
  frappe = { ui: { form: { on: (doctype, handlers) => (screen = handlers) } } }
  vi.stubGlobal('frappe', frappe)
  vi.stubGlobal('__', (text) => text)
  await import('../../apps/adm_crm/adm_crm/adm_crm/doctype/gohighlevel_import/gohighlevel_import.js')
})

// rule: R-form-1
test('a run can be started only while none is active', () =>
  fc.assert(
    fc.property(status, startedOn, flag, fc.boolean(), (status, started_on, dry_run, active) => {
      const form = show({ status, started_on, dry_run }, { active })
      expect(['Dry Run', 'Import'].map((label) => label in form.buttons)).toEqual([!active, !active])
      const stopped = ['Queued', 'Running', 'Failed'].includes(status)
      expect(form.notice !== '').toBe(active || stopped)
      if (!active) expect(form.notice.includes('error')).toBe(status === 'Failed')
    }),
  ))

// rule: R-form-2
test('the log of a run that wrote records can be opened', () =>
  fc.assert(
    fc.property(status, startedOn, flag, fc.boolean(), (status, started_on, dry_run, active) => {
      const form = show({ status, started_on, dry_run }, { active })
      form.buttons['View Log']?.()
      const log = ['open', 'List', 'GoHighLevel Import Log', { run: started_on?.split('.')[0] }]
      expect(form.done).toEqual(started_on && !dry_run ? [log] : [])
    }),
  ))

// rule: R-form-3
test('changed settings are saved before a run and the form shows the run', () =>
  fc.assert(
    fc.asyncProperty(status, fc.boolean(), fc.constantFrom('Dry Run', 'Import'), async (status, dirty, button) => {
      const form = show({ status }, { dirty })
      form.buttons[button]()
      await settle()
      const run = ['start', START, { dry_run: button === 'Dry Run' }]
      expect(form.done).toEqual([...(dirty ? [['save']] : []), run, ['reload']])
    }),
  ))

// rule: R-form-4
test('an import starts only after a yes and says when it overwrites', () =>
  fc.assert(
    fc.asyncProperty(status, flag, fc.boolean(), async (status, update_existing, agrees) => {
      const form = show({ status, update_existing }, { agrees })
      form.buttons.Import()
      await settle()
      expect(form.asked.map((question) => question.includes('overwrite'))).toEqual([Boolean(update_existing)])
      expect(form.done.some(([what]) => what === 'start')).toBe(agrees)
    }),
  ))
