# FinTrace

FinTrace is a payment operations and assurance demo for outbound vendor and supplier payments. It follows a synthetic payment from authorization through routing, settlement verification, and counterfactual analysis. The modular monolith uses Python's standard library, SQLite, and plain HTML, CSS, and JavaScript.

The Free Render Blueprint is ready for deployment. The table in [verification and blockers](REQUIREMENTS_TRACEABILITY.md#phase-4-verification) records the status of hosted and provider checks.

![Local public-mode preview showing the outcome of the integrated synthetic payment workflow](docs/images/fintrace-desktop.png)

[Mobile reconciliation preview](docs/images/fintrace-narrow.png)

## Integrations

- **FinTrace Assistant.** Gemini extracts a reviewable payment draft from redacted synthetic instructions. Its function calls are limited to authenticated, organization-scoped analysis tools. Use the browser confirmation button to copy a validated draft into SpendControl. A separate human action is still required to submit it. Manual entry remains available when Gemini is off or unavailable.
- **Cashfree Payouts sandbox.** Finance can explicitly select a configured sandbox route. PayRoute first validates the signed mandate and commits the submission reference. The worker polls by that same reference, with persisted leases and bounded delays across restarts. A signed webhook expedites a lookup. An uncertain outcome retains reservations, and provider-reported delivery stays separate from independent beneficiary evidence.
- **Anomaly review.** The optional Scikit-learn Isolation Forest uses amount, fees, delivery delay, and the number of prior transactions in a 24-hour window. Model training uses seeded synthetic normal records. A separate calibration set selects the threshold. A third held-out set supplies precision, recall, F1, and the confusion matrix. Statistical flags and financial verdicts stay separate.
- **Public fixture demo.** `--public-demo` gives each browser an isolated, expiring fixture session. Reset affects that session. Organization administration, paid AI access, and external payout execution are disabled.

[Local setup and GitHub/Render instructions](DEPLOYMENT.md) · [Measured benchmarks](BENCHMARKS.md) · [Verification and blockers](REQUIREMENTS_TRACEABILITY.md)

### Phase 3 API

| Endpoint | Authorized use |
| --- | --- |
| `GET /healthz` | Server and database readiness. |
| `GET /api/v2/integrations` | Availability for the authenticated organization. |
| `POST /api/v2/assistant/extract` | Requester sends `invoice_id` and synthetic `instruction`, receives fields for human review. |
| `POST /api/v2/assistant/ask` | Human organization members send synthetic `instruction`; the response distinguishes tool references from ungrounded model text. |
| `GET /api/v2/anomalies` | Finance reads model and held-out evaluation metadata where the native ML runtime is available. |
| `POST /api/v2/payments/{id}/anomaly` | Finance scores a saved report with an optional `threshold` in `[0, 1]`. |
| `POST /api/v2/payments/{id}/anomaly-review` | Finance records a flag review with `threshold`, `disposition`, and `note`. |
| `POST /api/v2/payments/{id}/route` or `/execute` | Finance explicitly selects `mode` of `synthetic` or `cashfree_sandbox`. Existing clients default to the synthetic mode. |
| `POST /api/webhooks/cashfree` | Signature-verified sandbox webhook, enabled only in private mode. |
| `POST /api/public-demo/session` or `/reset` | Same-origin public fixture session management. |

The automated provider tests verify Gemini and Cashfree contracts with mocks. Live verification uses separate private credentials and synthetic data. Windows Application Control blocked the native Scikit-learn module locally, so the native regression is skipped on this host. Render's Linux build records a held-out model evaluation when it succeeds.

The Phase 4 benchmark repeated the routing decisions and reconciliation counts for 50,000 synthetic records. Routing took **14.77 s** and standalone exact CSV reconciliation took **5.37 s** on the local Windows test host. These in-process timings exclude HTTP, SQLite persistence and provider calls. [Benchmark methodology and full results](BENCHMARKS.md)

## V2 organization workspace

Start a disposable organization demo from the directory containing `app.py`. Use a new database path to keep the existing instance separate. Keep the same signing key across restarts of a database with existing approvals.

```powershell
$env:FINTRACE_SIGNING_KEY = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
python -B app.py --port 8011 --db fintrace-v2-demo.db --demo
```

On first start, the server prints an initial password for the synthetic organization `synthetic-demo`. A repeat start preserves the existing accounts. Use `FINTRACE_DEMO_PASSWORD` to supply the initial password before provisioning, or run `python -B manage_ops.py --db fintrace-v2-demo.db synthetic-demo new-finance finance` to add an operator using a password prompt.

1. Open Settings and sign in as `requester`. Create a draft against the sample invoice in SpendControl, open it in Transactions, and submit it for approval. Organization forms and JSON use integer paise. The sample invoice is ₹1,000, entered as `100000`.
2. Sign in as `approver`. Approve the request in SpendControl. Approval reserves the maximum debit and records a signed mandate. For agent requests, a requester can issue a scoped token after selecting verified beneficiaries in Settings.
3. Sign in as `finance`. Compare providers in PayRoute, then execute the authorized payout using the same mandate. Inspect attempts, provider references and the audit in Transactions. An unknown result retains budget and funding reservations. Use investigation or a confirmed synthetic provider event against the original submission.
4. In PayReconcile, preview or import independent source CSVs. The sender debit, provider breakdown, and beneficiary receipt are separate evidence. Review proposed mappings and allocations. Save an investigation decision without deleting the original discrepancy.
5. In PaySim, compare routing strategies on a seeded workload, inspect run uncertainty, and download the experiment. Historical fixture replay is still available on the same page.

The standalone Phase 1 tools and demo below remain available. The organization workspace requires authentication at `/api/v2/*`. Sign-in uses `POST /api/v2/login` with `organization`, `username`, and `password`. Use the returned token in `Authorization: Bearer …`. The server derives organization, user and agent permissions from that token.

### V2 endpoints

| Workspace | Endpoints |
| --- | --- |
| Identity and settings | `GET /api/v2/context`, `POST /api/v2/logout`, `POST /api/v2/agents`, `POST /api/v2/agents/{id}/disable`, `POST /api/v2/policies`, `POST /api/v2/beneficiaries`, `POST /api/v2/beneficiaries/{id}/verify`, `POST /api/v2/invoices` |
| SpendControl | `GET` or `POST /api/v2/payments`, `GET /api/v2/payments/{id}`, `POST /api/v2/payments/{id}/submit`, `/decision`, or `/revoke` |
| PayRoute | `POST /api/v2/providers`, `POST /api/v2/payments/{id}/route`, `/execute`, `/recover`, or `/event` |
| PayReconcile | `GET` or `POST /api/v2/evidence`, `POST /api/v2/evidence/preview`, `GET /api/v2/evidence/{id}` or `/export`, `POST /api/v2/payments/{id}/reconcile` or `/link`, `GET /api/v2/payments/{id}/reconciliation`, `GET` or `POST /api/v2/exceptions/{id}` |
| PaySim | `GET` or `POST /api/v2/experiments`, `GET /api/v2/experiments/{id}` |

`POST /api/v2/payments` accepts the schema in `payout_schemas.payment_request`. Example:

```json
{"invoice_id":1,"amount":100000,"max_debit":103000,"max_fees":3000,"currency":"INR","deadline":"2027-01-08T12:00:00Z","providers":["A","B","C"],"methods":["bank_transfer"],"partial":false,"request_key":"invoice-1-operation"}
```

Use a future UTC deadline and an invoice in the authenticated organization. Execute with `{"key":"invoice-1-execution","strategy":"cost"}`. A duplicate key returns the stored operation's current state. Conflicting uses of the key are rejected.

### Evidence and strategy conventions

- CSV money is decimal rupees. Evidence timestamps require an offset and are stored in UTC. The canonical fields are `transaction`, `provider_reference`, `invoice`, `beneficiary`, `amount`, `currency`, `timestamp`, `fee`, `tax`, and `entry`. Each source needs the fields shown in its downloadable sample. Use a JSON mapping such as `{"amount":"Sender Amount"}` for a different header.
- A payout ID or known provider reference can make an exact link. Approximate and grouped candidates require explicit review. A reviewed provider link can map an external reference to a payment. Allocations across multiple payments are bounded and checked against the source amount. Imported approvals and provider reports retain their unauthenticated source status.
- The downloadable files use example IDs and dates. For a clean live demo, replace the transaction and submission IDs with the ones in Transactions, use evidence timestamps after approval and before the deadline, and use the actual synthetic quote for the sender bank and provider entries.
- Expiration, a changed beneficiary, or a new policy blocks unused mandates. A requester can revise an unsubmitted payment through Transactions, which revokes the old mandate and creates a draft requiring renewed approval. In-flight attempts retain the original contract and reservation during investigation. A verified reversal records a refund and reopens the financial question.
- On an installment-enabled invoice, finance can accept an independently confirmed partial credit while resolving the discrepancy. That releases only the unpaid principal for a new request and approval. Prior debits, the original mandate, and the exception history stay recorded.
- Provider estimates come from configured conservative priors and recent synthetic observations. PaySim uses declared assumptions and common seeded workloads with separate adaptive tuning. Its intervals summarize repeat variation in the fixture model.

### Migration and integration boundaries

On V2 startup the app creates organization tables, indexes, and append-only audit triggers. The `ops_migrations` table records the creation, revision-lineage, and reviewed-credit migrations. Existing legacy `runs` rows are left in place. The original Phase 1 history is local-only on non-loopback bindings. `FINTRACE_HOST`, `FINTRACE_PORT`, and `FINTRACE_DB` configure startup. Keep the signing key outside the repository. The demo bootstrap is limited to localhost.

The standard-library HTTP server remains in place and FastAPI/Pydantic migration is deferred. Private organizations use authenticated identities and synthetic providers by default. The public fixture server has session isolation and request limits. Actual hosting verification still depends on the deployment. PaySim uses pure routing score arithmetic and isolated model assumptions.

## Run locally

Use Python 3.10 or newer. Run these commands from the directory containing `app.py`.

```powershell
python -B app.py
```

Open [FinTrace on localhost](http://127.0.0.1:8000). Stop the server with Ctrl+C. On Windows, use `py` or the full path to your interpreter if `python` is unavailable. If port 8000 is already in use, start an isolated demo on port 8011 with a new SQLite file.

```powershell
python -B app.py --port 8011 --db fintrace-phase1-demo.db
```

Run verification with:

```powershell
python -B -W error::ResourceWarning -m unittest discover -s tests -v
node --check static/app.js
node --test tests/test_frontend.cjs
```

Node.js 18 or newer is needed only for the optional JavaScript checks. Tests use temporary SQLite files and local HTTP ports.

To repeat the browser smoke test, start the isolated preview shown above. Run this in a second terminal with Node.js 22 or newer and replace the executable path if your Chromium browser is installed elsewhere.

```powershell
node tests/browser_smoke.cjs http://127.0.0.1:8011 'C:\Program Files\Google\Chrome\Application\chrome.exe'
```

For the V2 role-to-role browser test, start a fresh synthetic demo database with `--demo` and set `FINTRACE_BROWSER_V2_PASSWORD` in the test terminal to that demo account password. The browser test creates a synthetic payment and evidence in that disposable database.

## Demo walkthrough

1. In **Overview**, run **Gateway A settles late** with the default ₹1,000 credit, ₹1,020 debit cap, and 24-hour deadline. Gateway A quotes ₹10 and 12 hours. Its fixture settles after 48 hours. The amounts match and the original intent is violated.
2. Open **PaySim** and inspect historical replay. Gateway B's fixture settles in 6 hours with ₹5 more in quoted charges. Gateway C exceeds the original cap. Replay compares outcomes under the same authorization.
3. Run **Gateway A times out after submission**. The audit records the submitted attempt and unknown outcome. Settlement fields remain unknown and the recommendation is to verify the original attempt.
4. Run **Gateway A fails before submission**. Gateway A confirms that funds were never transferred. Gateway B can be attempted under the same authorization. Reduce the debit cap to ₹1,010 to see failover stop when no eligible alternative remains.
5. In **SpendControl**, change the requested recipient or amount to see a block. In **PayRoute**, toggle Gateway A off, or edit provider fees and taxes to see how the total quote changes eligibility.
6. In **PayReconcile**, load all three sample CSVs and reconcile. Expect six references, two financially matched records, five exceptions, and two intent violations. Clear the approvals CSV and run again to see the same financial comparison with the original intent unverified. Expand a row to see evidence values and source lines.
7. Open **History** to inspect a saved run. Export the run or standalone reconciliation report as JSON.

Scenario descriptions name the affected provider. With an eight-hour deadline, Gateway B can be selected even in the late-settlement scenario. Its fixture still settles on time.

## Architecture

```mermaid
flowchart LR
    I[Original approval] --> S[SpendControl]
    S -->|Authorized| P[PayRoute]
    S -->|Blocked| H[Local run history]
    P --> E[Synthetic attempts]
    E --> R[PayReconcile]
    R --> L[PayReplay]
    L --> H
    A[Standalone approval CSV] --> R
    G[Standalone gateway CSV] --> R
    B[Standalone settlement CSV] --> R
```

| File | Responsibility |
| --- | --- |
| `payment_values.py` | Shared exact-money and time validation. |
| `spendcontrol.py` | Validate an approval and check a requested payment against it. |
| `payroute.py` | Rank quotes and capture synthetic attempt states and observed values. |
| `payreconcile.py` | Compare quote and settlement evidence, then verify the original approval independently. |
| `payreplay.py` | Compare eligible counterfactual routes under the frozen approval. |
| `engine.py` | Coordinate the integrated workflow, fixture outcomes, and audit events. |
| `app.py` | Serve the browser and API, and persist idempotent simulation runs in SQLite. |
| `templates/`, `static/`, `samples/`, `tests/` | Browser UI, synthetic files, and automated verification. |

SpendControl, PayRoute, and PayReconcile have standalone Python functions, REST endpoints, and browser pages. The integrated fixture scenario calls the same engines. PaySim adds isolated strategy experiments and retains historical replay.

## Financial model and evidence

- Supported payments are single-currency INR payouts. The sender pays fees and taxes. A complete record must satisfy **beneficiary credit = principal** and **sender debit = principal + fee + tax**. Differences require investigation.
- JSON money values are integer paise. CSV and UI money values are nonnegative decimal rupees with at most two fractional digits. Input principal, beneficiary credit, approved debit cap, fee and tax are capped at ₹1,000,000 each. Evidence debit fields can represent the sum of three supported components. Approved principal and cap are positive. Deadlines and route estimates use whole hours from 1 to 720. Observed settlement hours can range from 0 to 10,000.
- A quote captures expected money and recipient. A settlement record captures observed values. The approved-intent input authorizes the beneficiary, exact credit, debit cap, and deadline. Matching quote and settlement amounts can coexist with a missed deadline or wrong recipient under the original approval.
- A sender debit alone leaves beneficiary credit unverified. Explicit financial inconsistencies are mismatches. Missing financial evidence is marked insufficient. Intent remains unverified when the approval is missing or ambiguous, or settlement evidence is incomplete. A known violation can still be flagged when other observations are absent.

### CSV inputs

| Source | Header |
| --- | --- |
| Gateway quote | `reference,recipient,expected_credit,expected_debit,principal,fee,tax` |
| Settlement evidence | `reference,recipient,credit,debit,settlement_hours,principal,fee,tax` |
| Independent approved intent | `reference,recipient,amount,max_debit,deadline_hours` |

Gateway and settlement files are required. The approval file is optional. Duplicate approvals make the original intent ambiguous. The report keeps each imported record, its source role and CSV line, and the expected, observed, and independently approved values. References match exactly after trimming whitespace. PayReconcile surfaces duplicate, missing, and orphan records for review. Each input supports up to 2,000 records and 250,000 UTF-8 bytes.

For legacy quote and settlement files, the principal, fee, and tax columns may be omitted. Provide a complete breakdown to establish a clean financial match. Legacy gateway cap and deadline fields are retained as gateway metadata and cannot verify intent. Leave absent settlement details blank.

## REST API

All POST endpoints accept JSON. This is an example for a default supplier payment:

```json
{"recipient":"Supplier One","amount":100000,"max_debit":102000,"deadline":24}
```

| Method and path | Input and result |
| --- | --- |
| `GET /api/config` | Scenario labels, provider-specific descriptions, and default quotes. |
| `POST /api/authorize` | `intent` and `request` (recipient and amount). Returns the decision and reasons. |
| `POST /api/route` | `intent` and `providers` (id, name, fee, estimate, available, optional tax). Returns ranked candidates with quoted total debit and selection. |
| `POST /api/reconcile` | `gateway_csv`, `bank_csv`, and optionally `intent_csv` as CSV strings. Returns per-reference evidence and a summary. |
| `POST /api/simulate` | `scenario`, `amount`, `max_debit`, `deadline`; optional `recipient`, `request_recipient`, `request_amount`, and `request_key`. Returns the saved simulation and its evidence. |
| `GET /api/history` | Up to 100 recent saved simulations, including older results in their stored format. |

Send the same simulation payload and request key to retrieve the original result, including its run ID. This example triggers the confirmed pre-submission failure fixture:

```json
{"scenario":"presubmit","amount":100000,"max_debit":102000,"deadline":24,"request_key":"demo:presubmit-001"}
```

This reconciliation example produces a financial match and an intent violation because the approval requires settlement within 24 hours.

```json
{
  "gateway_csv":"reference,recipient,expected_credit,expected_debit,principal,fee,tax\nTX-001,Supplier One,1000,1010,1000,10,0\n",
  "bank_csv":"reference,recipient,credit,debit,settlement_hours,principal,fee,tax\nTX-001,Supplier One,1000,1010,48,1000,10,0\n",
  "intent_csv":"reference,recipient,amount,max_debit,deadline_hours\nTX-001,Supplier One,1000,1020,24\n"
}
```

A supplied key is 1–128 ASCII letters, digits, dots, underscores, colons, or hyphens. It starts with a letter or digit. Invalid keys and same-key payload changes return HTTP 400. Omitting the key generates a fresh identifier. Independently submitted operations without a shared key are separate runs. The browser retains the key for an unchanged request after an uncertain response and uses a new key after a confirmed result. SQLite serializes the check and insert even for concurrent requests.

New reports include `schema_version`, a transaction state timeline, per-provider attempts with transfer certainty, quote and observed fields, and audit events marked executed, blocked, failed, or skipped. `selected` is the initial routing decision and `execution_provider` identifies the last actual simulated attempt. Old history remains in its stored format. When inspecting a legacy timeout, the UI and its export suppress unverified actual values.

## Scope and limitations

Use synthetic data throughout. Keep credentialed testing on localhost. The optional private payout adapter is fixed to Cashfree's sandbox, and the public demo uses fixture providers. Imported approval files are treated as evidence with an unauthenticated source. FinTrace is a portfolio demonstration; production security, compliance, real transfers and guaranteed settlement are outside its scope. Free Render can discard anonymous demo history when the instance restarts. The initial code was generated with AI assistance.
