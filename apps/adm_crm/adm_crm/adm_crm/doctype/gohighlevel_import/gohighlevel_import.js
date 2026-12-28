/* global frappe, __ */

const START = 'adm_crm.adm_crm.doctype.gohighlevel_import.gohighlevel_import.start'

frappe.ui.form.on('GoHighLevel Import', {
  refresh(frm) {
    frm.set_intro('')
    if (frm.doc.__onload?.active) {
      frm.set_intro(__('Running in the background. You can close this page.'), 'blue')
      return
    }
    if (['Queued', 'Running'].includes(frm.doc.status)) {
      frm.set_intro(__('The last run was stopped before it finished. Run it again to continue where it left off.'), 'orange')
    } else if (frm.doc.status === 'Failed') {
      frm.set_intro(__('The last run stopped at an error. Fix it, then run it again to continue where it left off.'), 'red')
    }
    frm.add_custom_button(__('Dry Run'), () => start(frm, true))
    frm.add_custom_button(__('Import'), () => {
      frappe.confirm(__('Import this GoHighLevel location into the CRM?'), () => start(frm, false))
    }).addClass('btn-primary')
  },
})

async function start(frm, dry_run) {
  if (frm.is_dirty()) await frm.save()
  await frappe.call({ method: START, args: { dry_run }, freeze: true })
  await frm.reload_doc()
}
