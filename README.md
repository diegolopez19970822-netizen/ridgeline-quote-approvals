# Ridgeline Quote Approvals

Prices draft quotes, flags problem lines, routes each quote to the right approver, and records every approval step. All data is fictional.

## Repository

https://github.com/diegolopez19970822-netizen/ridgeline-quote-approvals

| Path | What it is |
|---|---|
| `ridgeline/` | The service: pricing, stock client, routing, approval steps, storage and API |
| `approval_config.toml` | Thresholds, time limits and sign-off settings |
| `outputs/routing_results.json` | Results for the 10 sample drafts |
| `DECISIONS.md` | How each unclear policy rule was handled, and open questions for Ridgeline |
| `tests/` | Automated tests |
| `reporting_db/`, `draft_quotes.json`, `approval_rules.md`, `mock_stock_api.py` | The supplied data pack |

## How to run

You need Python 3.12 or later. Set up once, from the project folder:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1        # macOS or Linux: source .venv/bin/activate
pip install -r requirements.txt
```

Start the mock stock API and leave it running:

```powershell
python mock_stock_api.py
```

In a second window, activate `.venv` again, then run any of these:

```powershell
python -m ridgeline.write_results     # route the 10 drafts and write outputs/routing_results.json
python -m ridgeline.show_failures     # show the stock API failing, each retry, and old reporting data
python -m unittest discover -s tests -t .
```

The last two do not need the mock API. To use the approval API:

```powershell
$env:RIDGELINE_NOW = "2026-10-12T09:30:00-05:00"     # macOS or Linux: export RIDGELINE_NOW=...
python -m ridgeline.show_drafts                      # route the drafts and save them in data/quotes.db
python -m uvicorn --factory ridgeline.api:create_app # then open http://127.0.0.1:8000/docs
```

| Endpoint | Purpose |
|---|---|
| `GET /quotes`, `GET /quotes/{draft_id}` | List and view quotes |
| `GET /quotes/{draft_id}/audit` | View the audit log |
| `POST /quotes/{draft_id}/approve` | Complete the current step, with a note for each flag |
| `POST /quotes/{draft_id}/reject` | Return the quote to the specialists, with a reason |

Every request needs an `X-User-Id` header with an ID from `reporting_db/approvers.csv`, such as `S02`. Settings are environment variables: `.env.example` lists the names and `ridgeline/config.py` explains them. The app does not load a `.env` file by itself.

## Approach

```mermaid
flowchart TD
    D[Draft quote] --> P[Price it and check each line]
    R[(Reporting database<br/>read-only)] --> P
    S[Stock API<br/>read-only] --> P
    P --> Q{Same RFQ and lines<br/>within 24 hours?}
    Q -- Yes --> X[Duplicate, linked to the original]
    Q -- No --> V[Specialist review<br/>a note for every flag]
    V -- Specialist only --> C{Contract prices<br/>still valid?}
    V -- Manager or VP needed --> M[Manager or VP approval<br/>quote is locked]
    M --> C
    C -- Yes --> A[Final sign-off: approved]
    C -- No --> T[Stopped]
    V & M & A & X & T --> L[(SQLite: quotes, approvals, audit log)]
```

**Key decision:** the policy says a specialist gives "final approval", but also that managers approve "after specialist review". Both hold if the order is specialist review, then manager or VP, then specialist sign-off. For specialist-only quotes, the review and sign-off are one action. The final sign-off can be turned off in the config file. All 14 decisions are in `DECISIONS.md`.

- **Money:** always `Decimal`. Only the quote total is rounded, and tiers use the unrounded discount, so 15.376% needs a manager.
- **One source for each rule:** people, backups and absences come from `approvers.csv`; limits come from `approval_config.toml`.
- **Status in the results file:** `specialist_only` or `approver_required` is the approval level. Flags must still be resolved first.

**Stubs, not built yet:**

- **Editing a quote:** approved quotes are locked, and a correction needs a new draft.
- **Repricing:** an expired contract price stops the quote, but does not recalculate it.
- **Login:** `X-User-Id` is trusted as sent.
- **Alerts:** "no approver available" is only written to the application log.

## Reliability

- **Stock API:** each request times out after 2 seconds and is tried up to 4 times, waiting longer each time and respecting the server's retry hint.
- **Outage:** the quote is still priced and routed. Each line is flagged "stock unavailable after retries", and a specialist must add a note before approving. A failed request is never treated as "part not found".
- **Old data:** stock readings over 24 hours old and exports over 36 hours old are flagged.
- **Reprocessing:** the same `draft_id` returns its saved result. Duplicates are found across runs.
- **Simultaneous requests:** each approval runs in a database transaction, so a double click counts once.
- **Audit log:** records who, what, when, and the status before and after. Database triggers block changes and deletions. Refused attempts are not recorded.

## Production

**Deployment without SAP writes**

- Run the API as a container behind the company login, which sets the user ID.
- Give it read-only credentials for the reporting database and the stock API, and none for SAP. The code has no SAP connection.
- Replace SQLite with PostgreSQL, and give the app permission to add audit entries but not change them.
- Start in shadow mode: compare its routing with real decisions before anyone relies on it.

**Monitoring draft-to-approval time**

- Measure from the draft's `created_at` to the audit entry that sets `approved`. Track the median and 95th percentile by approval level and region.
- Break it down by step to see where quotes wait, and alert on quotes that wait too long or have no approver.
- Also track stock API failures, export age, and flag, rejection and duplicate rates.

**Changing rules without a release**

- Limits are in `approval_config.toml`, and `RIDGELINE_RULES` can point to a copy outside the code. Today a change needs a restart, but no new build.
- Next, store rules as versions with a start date and a second person's approval, and save the version used with each quote.

**With two more weeks**

- **Week 1:** company login, editing and repricing with a new approval round, and email or chat alerts.
- **Week 2:** a simple review screen, PostgreSQL, versioned rules, a monitoring dashboard, and a shadow run on real drafts.
- **Throughout:** get Ridgeline's answers to the open questions in `DECISIONS.md`.
