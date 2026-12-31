# Frappe CRM for Advanced Digital Marketing LTDA

Frappe CRM v16.9.0 for the businesses Advanced Digital Marketing LTDA runs, one Frappe site per business at `<business>.crm.advanceddigitalmarketingltda.com`. Each site has its own database, users, Twilio account and settings. `adm_crm`, installed in every site, adds two-way texting on the business's main number, call forwarding to an answering service (SAS) with call logs, and the fields the GoHighLevel import needs.

| Path | What it is |
| --- | --- |
| `compose.yaml` | Coolify Docker Compose stack |
| `Dockerfile` | Frappe's CRM image, pinned by digest, plus `adm_crm` |
| `apps/adm_crm` | The custom app |
| `scripts/ghl_import.py` | GoHighLevel to Frappe CRM import |

## Deploy in Coolify

1. New resource, Docker Compose, this repository, compose file `compose.yaml`.
2. Set the variables in `.env.example`. `SITES` lists one site per business, separated by commas.
3. Give only the `frontend` service domains: one per site, separated by commas, each with `:8080`, for example `https://ilcp.crm.advanceddigitalmarketingltda.com:8080,https://itpc.crm.advanceddigitalmarketingltda.com:8080`. The `:8080` tells Coolify's proxy which container port to send to; people open `https://itpc.crm.advanceddigitalmarketingltda.com` on port 443.
4. DNS: an A record per site (or one wildcard `*.crm`) in the advanceddigitalmarketingltda.com zone, pointing at the server.
5. Deploy. `migrate` creates each site in `SITES` that does not exist yet and runs `bench migrate` on every site, on each deploy.

The stack has its own Coolify network and volumes (`sites`, `logs`, `db-data`, `redis-queue-data`) and publishes no ports. MariaDB and Redis are reachable only inside it. Other Coolify resources are not touched. All sites share the stack's containers; each site has its own database.

To add a business: add its site to `SITES` and its domain to `frontend`, add its DNS record, redeploy, then set the new site up as below.

To upgrade Frappe CRM, change the tag and digest in `Dockerfile` to a newer `ghcr.io/frappe/crm` release and redeploy.

### Setting up a new site

1. Log in as Administrator with `ADMIN_PASSWORD`, then change that site's Administrator password. Frappe CRM's guided setup offers demo data on the first visit; skip it.
2. Set the site's time zone (Desk, System Settings).
3. CRM Settings, Twilio: the business's Twilio account (or subaccount) SID and auth token. On save Frappe CRM creates its own API key and TwiML app in that account.
4. Desk, ADM Phone Settings: turn on texting, set the business's texting number, and add a forwarding rule per Twilio number with the SAS number it rings. Put the SID (MG…) of the Messaging Service that holds the texting number for its A2P 10DLC campaign in Messaging Service SID (Twilio Console, Messaging, Services); texts are then sent through that service.

## Twilio webhooks

On each Twilio number, with the site of the business that owns it:

| Twilio number setting | URL |
| --- | --- |
| A message comes in (HTTP POST) | `https://<site>/api/method/adm_crm.sms.api.inbound` |
| A call comes in (HTTP POST) | `https://<site>/api/method/adm_crm.voice.api.incoming` |

Every request is checked against the Twilio signature with the auth token in that site's CRM Twilio Settings.

## What the app adds

- **SMS Message**, linked to a lead or deal. A Texts tab on each lead and deal shows the thread, with saved replies and pictures, and updates live. The Text button in the header opens it.
- Texts from an unknown number create a lead with source SMS. Assignees get a notification for each reply.
- STOP, STOPALL, UNSUBSCRIBE, CANCEL, END, QUIT, REVOKE and OPTOUT add the number to **SMS Opt Out**; START, UNSTOP and YES remove it. Twilio error 21610 also adds it. Opted-out numbers cannot be texted from the CRM.
- Calls to a forwarded number ring SAS and are logged as CRM Call Logs on the lead or deal, with SAS outcome and notes fields for the person who follows up.
- Texts show in each record's Activity tab.

## GoHighLevel import

In the business's site, open the CRM's app menu and choose **GoHighLevel Import** (System Managers only). Fill in the location's Private Integration token, location ID, business name and GoHighLevel phone number, then:

- **Dry Run** reads GoHighLevel and reports the counts without writing to the CRM.
- **Import** moves the data. Running it again skips what is already imported, so a run stopped by an error or a redeploy continues where it left off.
- **Update Records Already Imported** makes the next run bring leads, contacts, deals and notes from an earlier import back in line with GoHighLevel instead of skipping them. GoHighLevel wins: changes made to the imported fields in the CRM are overwritten, a field emptied in GoHighLevel is emptied, a contact keeps only its GoHighLevel email and phone number, and a deal only its GoHighLevel contact. An owner without a CRM user leaves the record's owner as it is. Texts, calls and pictures are only added, and so are tags and opt-outs.
- **View Log** lists what the last import created and updated, with old and new values, and its errors. Each line is saved with its record, so a run that was cut off has its log too. Dry runs only write the report.

The import never deletes a record. One deleted in GoHighLevel stays in the CRM.

A record the CRM rejects, such as a contact with an invalid email, is left out and listed under **Needs a look** in the report, and the import carries on. Correct it in GoHighLevel and run the import again to move it. Contacts, users and pictures that GoHighLevel no longer has are listed there too: a deleted user's records move without an owner, and a text moves without its deleted picture. The same list names texts and calls whose GoHighLevel status or length is missing or unknown, and leads that have since become deals.

The import runs in the background. The report lists what moved and what stays in GoHighLevel, and each run's report stays attached to the screen as a private file. Set the site's time zone first (Desk, System Settings): texts and calls are saved in it. All sites share one worker for long jobs, so other long jobs wait while an import runs.

The same import runs from a terminal, where it always skips what is already imported and keeps no log. Create API keys for a CRM user in the site (Desk, User, API Access), then from a checkout of this repository:

```sh
export GHL_TOKEN=... GHL_LOCATION_ID=...
export FRAPPE_URL=https://itpc.crm.advanceddigitalmarketingltda.com FRAPPE_API_KEY=... FRAPPE_API_SECRET=...
python3 scripts/ghl_import.py --business "Island Time" --business-number +18323044099 \
  --report ghl-import-island-time.md --dry-run
```

Drop `--dry-run` to write. The script needs Python 3.10 or later and `requests`.

## Tests

The tests of `adm_crm` are in `apps/adm_crm/adm_crm/tests`, and those of its two scripts for the browser in `tests/js`. Each test checks a rule in `.test-lock/rules` over generated inputs. They need a machine with Docker, pipx and Node.js 22.22.2 or later:

```sh
bash scripts/ci/setup.sh  # once: a bench with the versions in the Dockerfile, MariaDB, Redis and four test sites
bash scripts/ci/test.sh   # every test
bash scripts/ci/run_tests.sh 1 --module adm_crm.tests.test_phone  # one module, on test site 1
```

`scripts/ci/mutation.py` breaks the product code changed since `$TEST_LOCK_BASE` on purpose, one break at a time, and fails when the tests catch too few of them.

## Backups

Coolify's scheduled backups cover the `db-data` and `sites` volumes. `bench --site <site> backup --with-files` in the `backend` container writes a database and files backup to `sites/<site>/private/backups`.
