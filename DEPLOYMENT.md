# Run and host FinTrace

## Local synthetic workspace

Use Python 3.14 with the pinned packages from `requirements.txt`. The server and the local simulation workflows also work when the optional Isolation Forest runtime cannot load. Keep the real application database out of test commands.

```powershell
# Run from the FinTrace repository root.
py -3.14 -m venv .venv-phase3
& .\.venv-phase3\Scripts\python.exe -m pip install -r requirements.txt
if (-not $env:FINTRACE_SIGNING_KEY) {
    $env:FINTRACE_SIGNING_KEY = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
}
& .\.venv-phase3\Scripts\python.exe -B app.py --port 8011 --db fintrace-phase3-demo.db --demo
```

Open http://127.0.0.1:8011 and sign in to `synthetic-demo` as `requester`, `approver`, or `finance`. The initial demo password is printed at provisioning unless provided through `FINTRACE_DEMO_PASSWORD`. Store the same signing key securely outside the repository for restarts of this database. A changed key makes existing mandate signatures unverifiable.

### Private optional integrations

- **Gemini.** Set `FINTRACE_AI_ENABLED=1`, `FINTRACE_AI_ORG=synthetic-demo`, and `GEMINI_API_KEY` in the environment of the private process. Set `GEMINI_MODEL` to select a compatible model. The default is `gemini-3.5-flash-lite`. Transactions and evidence stored in the app remain local unless a specific assistant tool returns its redacted, bounded result. Only send synthetic prompts. [Gemini model and API reference](https://ai.google.dev/gemini-api/docs/models/gemini-3.5-flash-lite)
- **Cashfree.** Provision a dedicated, private synthetic organization and pre-register test recipients in the Cashfree sandbox dashboard. Verify the local synthetic alias, then configure a mapping such as `{"sbx-test:v1":"TESTBENEFICIARY"}` in `FINTRACE_CASHFREE_BENEFICIARIES`. The suffix is the locally verified beneficiary version. Set `FINTRACE_SANDBOX_ENABLED=1`, `FINTRACE_CASHFREE_ORG` to that organization slug, `CASHFREE_PAYOUT_CLIENT_ID`, and `CASHFREE_PAYOUT_CLIENT_SECRET` to sandbox credentials. If required by Cashfree, configure an allowlisted source IP or its documented `x-cf-signature` via `CASHFREE_PAYOUT_SIGNATURE`. Set `CASHFREE_PAYOUT_WEBHOOK_SECRET` to the oldest active sandbox client secret if it differs from the outbound secret. Configure provider code `CASHFREE_SANDBOX`; allow that provider and bank transfer in a new signed mandate. The test amount range is ₹1 to ₹1,000. Select **Cashfree sandbox** explicitly during comparison and execution. [Cashfree Payouts V2 transfer contract](https://www.cashfree.com/docs/api-reference/payouts/v2/transfers-v2/standard-transfer-v2)
- **Polling and callbacks.** The private worker looks up the stored transfer ID. A signed event at `POST /api/webhooks/cashfree` expedites inquiry and does not establish a new payout. Use TLS and a private sandbox deployment to receive webhooks. The public demo denies callbacks. After an ambiguous response, use Transactions to inspect or schedule an additional lookup. No new transfer is created by polling. [Status inquiry](https://www.cashfree.com/docs/api-reference/payouts/v2/transfers-v2/get-transfer-status-v2), [Cashfree webhook verification](https://www.cashfree.com/docs/api-reference/payouts/v2/webhooks/webhooks-v2)

### Verify Gemini privately

In PowerShell, enter the secrets using masked prompts. Keep the values in this shell and use a new database for this run.

```powershell
$env:FINTRACE_PUBLIC_DEMO = '0'
$env:FINTRACE_SANDBOX_ENABLED = '0'
$env:FINTRACE_AI_ENABLED = '1'
$env:FINTRACE_AI_ORG = 'synthetic-demo'
$env:GEMINI_MODEL = 'gemini-3.5-flash-lite'
$env:GEMINI_API_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'Gemini API key' -AsSecureString)).Password
$env:FINTRACE_SIGNING_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'Signing key, at least 32 characters' -AsSecureString)).Password
$env:FINTRACE_DEMO_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host 'Local demo password, at least 12 characters' -AsSecureString)).Password
& .\.venv-phase3\Scripts\python.exe -B app.py --host 127.0.0.1 --port 8011 --db fintrace-phase4-local.db --demo
```

1. Sign in to `synthetic-demo` as `requester`, open **Assistant** and choose the sample ₹1,000 invoice. Ask for a ₹1,000 credit, a ₹1,025 debit cap, a ₹25 fee cap and a specific future UTC deadline. Choose **Extract for review**. Confirm that **Structured output** shows `amount` 100000, `max_debit` 102500 and `max_fees` 2500 in paise, plus the specified deadline.
2. Enter “Show recent transaction history” in **Synthetic question**, then select **Ask FinTrace**. A successful tool call shows **Model explanation with backend references** and `kind: "recorded_history"` under **Structured output**. A fresh workspace can return an empty `records` list. Existing synthetic payments can also supply `payment:` evidence references.

### Verify populated Gemini history privately

Use the masked local setup above and a disposable database. As the requester, create a synthetic draft against the sample invoice and record its displayed payment ID, state and amount. Keep it as a draft. Ask “Show recent transaction history” and compare **Structured output** against the local Transactions view. Check that the expected ID, state and amount are present, and that the evidence includes the corresponding `payment:` reference. Separately compare the generated explanation with the structured rows. A grounded response records a successful backend tool call. Its prose still requires review. This procedure requires a configured private Gemini key. Multi-requester and cross-organization isolation are covered by local mocked regression tests. On December 17, 2026, populated-history retrieval was also verified through genuine Gemini API calls for two requesters and a same-organization finance identity. The separate organization's records were checked locally and remained excluded from the live responses. See the [traceability matrix](REQUIREMENTS_TRACEABILITY.md) for results and limitations.

### Enter Cashfree credentials locally

Select a verified test beneficiary in the Cashfree Payouts sandbox, or register one using the official sandbox example account `1223334444` and IFSC `HDFC0000001`. In FinTrace, sign in as `finance`, add and verify a local synthetic alias such as `sbx-test-supplier`, and record the version shown in Settings. Stop the private app with Ctrl+C. Enter the values through masked prompts in the same PowerShell window so the app retains the existing signing key and demo password. [Cashfree sandbox beneficiary example](https://www.cashfree.com/docs/api-reference/payouts/v2/beneficiary-v2/create-beneficiary-v2)

```powershell
$env:FINTRACE_SANDBOX_ENABLED = '1'
$env:FINTRACE_CASHFREE_ORG = 'synthetic-demo'
$env:CASHFREE_PAYOUT_CLIENT_ID = [System.Net.NetworkCredential]::new('', (Read-Host 'Sandbox Client ID' -AsSecureString)).Password
$env:CASHFREE_PAYOUT_CLIENT_SECRET = [System.Net.NetworkCredential]::new('', (Read-Host 'Sandbox Client Secret' -AsSecureString)).Password
$testBeneficiary = Read-Host 'Pre-registered Cashfree test beneficiary ID'
$env:FINTRACE_CASHFREE_BENEFICIARIES = ConvertTo-Json -Compress -InputObject @{'sbx-test-supplier:v1' = $testBeneficiary}

$cashfreeHeaders = @{
    'x-client-id' = $env:CASHFREE_PAYOUT_CLIENT_ID
    'x-client-secret' = $env:CASHFREE_PAYOUT_CLIENT_SECRET
    'x-api-version' = '2024-01-01'
}
if ($env:CASHFREE_PAYOUT_SIGNATURE) {
    $cashfreeHeaders['x-cf-signature'] = $env:CASHFREE_PAYOUT_SIGNATURE
}
$testId = [Uri]::EscapeDataString($testBeneficiary)
(Invoke-RestMethod "https://sandbox.cashfree.com/payout/beneficiary?beneficiary_id=$testId" -Headers $cashfreeHeaders -MaximumRedirection 0).beneficiary_status
```

Start or restart the private process from that shell. Use only Cashfree **sandbox** credentials. If the test account requires an IP signature, set `CASHFREE_PAYOUT_SIGNATURE` using a masked prompt. If the oldest active sandbox secret differs from the outbound secret, optionally set `CASHFREE_PAYOUT_WEBHOOK_SECRET` the same way. Keep all values out of Git and screenshots. Public demo startup ignores these integrations.

1. Once the sandbox beneficiary lookup returns `VERIFIED`, restart the same private database. As `finance`, record a 100-paise local invoice for the verified alias and configure provider `CASHFREE_SANDBOX` with the Bank transfer method.
2. As `requester`, create and submit the 100-paise draft. Allow only `CASHFREE_SANDBOX` and Bank transfer, use a future UTC deadline, and set the debit and fee caps to cover the configured fee and tax. Sign in as `approver` and approve it. The signed mandate freezes the beneficiary mapping. A changed mapping requires renewed approval.
3. As `finance`, select **Cashfree sandbox** in PayRoute. Compare eligible quotes and execute the authorized payment once. In Transactions, record the resulting state, presence of a provider reference and the outcome of an inquiry. If the submission is pending or uncertain, use Transactions to look up the original transfer or wait for the worker. Localhost polling works without a webhook. [Cashfree transfer status](https://www.cashfree.com/docs/api-reference/payouts/v2/transfers-v2/get-transfer-status-v2)

For a read-only provider confirmation, take the **Submission** UUID from Transactions and reuse the headers from the beneficiary check. FinTrace uses that UUID without hyphens as Cashfree's transfer ID.

```powershell
$transferId = ([Guid](Read-Host 'Original FinTrace submission UUID')).ToString('N')
$transfer = Invoke-RestMethod "https://sandbox.cashfree.com/payout/transfers?transfer_id=$transferId" -Headers $cashfreeHeaders -MaximumRedirection 0
[pscustomobject]@{
    status = $transfer.status
    status_code = $transfer.status_code
    transfer_ref_present = [bool]$transfer.cf_transfer_id
}
```

The integration test suite uses isolated mocks. Record live Gemini extraction and tool references, and live Cashfree authorization, submission and inquiry separately in the [traceability matrix](REQUIREMENTS_TRACEABILITY.md). Cashfree’s final success indicates provider-reported delivery. PayReconcile still requires independent beneficiary evidence for its verified credit verdict.

### Supported ML runtime

The installed CPython 3.14 Windows wheels were compatible at installation. This Windows host blocked Scikit-learn's compiled `_isfinite` module under Application Control and had no installed WSL distribution. The private app reports the model as unavailable when the import is blocked. On an approved CPython 3.14 Linux environment, use:

```bash
python3.14 -m venv .venv-phase3
. .venv-phase3/bin/activate
python -m pip install -r requirements.txt
python -B -m unittest discover -s tests -p test_phase3.py -v
python -B benchmarks.py --sizes 1000 10000 50000
```

The existing Free Render Web Service runs the native model fit at build time and emits a `FINTRACE_ML_VERIFICATION` JSON line. The Phase 4 build successfully measured held-out precision, recall and F1 on Linux. See the [evaluation and limitations](BENCHMARKS.md#isolation-forest-evaluation). The public demo keeps its fixture workflows.

## Existing Free Render service

The [public FinTrace demo](https://fintrace-hg7i.onrender.com/) runs on a manually configured Render Web Service connected to the FinTrace GitHub repository. The operator reported a 49.1-second deployment. Use the existing service for updates. [render.yaml](render.yaml) records the matching configuration.

1. Review staged filenames and content before pushing to GitHub. Keep secrets, local databases, virtual environments, caches and backups outside the release.
2. Keep the web service on **Free** with the build command from `render.yaml`, `python -B app.py --public-demo` for startup, and `/healthz` for readiness. Render supplies `PORT`. Keep the generated signing key in the service environment, set `FINTRACE_AI_ENABLED=0` and `FINTRACE_SANDBOX_ENABLED=0`, and leave provider credentials unset. [Render health guidance](https://render.com/docs/troubleshooting-deploys)
3. Verify `/healthz`, desktop and mobile navigation, the standalone engines, replay, the integrated fixture and session-scoped reset after deployment. Verify rejection of cross-origin resets and organization, assistant, payout and webhook requests.

Render’s Free filesystem is ephemeral. Anonymous SQLite demo records can reset on restart, spin-down or redeploy. The first request after idle time may wait for a cold start. [Render Free web services](https://render.com/docs/free)

The browser script exercises both viewport sizes, intentionally drops its own session cookie, verifies the reset notice, and resets its own fixture session. Chromium diagnostics identify startup, port-file discovery, DevTools HTTP, WebSocket, or application assertions. They retain selected browser diagnostics and omit raw browser output.

```powershell
$env:FINTRACE_BROWSER_PUBLIC = '1'
node tests/browser_smoke.cjs https://fintrace-hg7i.onrender.com 'C:\Program Files\Google\Chrome\Application\chrome.exe'
```

Public readiness checks read the expected columns in the public session and run tables and respond with a generic status. Reload or reset after session loss, then explicitly submit a new run. The browser keeps a pending request key after an uncertain outcome within a resumed session. The public mode serves fixture workflows only. Its anonymous session cookie is HttpOnly, Secure and SameSite Strict. Sessions expire after two hours, with 400 live sessions and 24 saved runs per session. Render's public instance uses a separate temporary database.
