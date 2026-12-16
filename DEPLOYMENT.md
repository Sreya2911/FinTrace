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

1. Sign in to `synthetic-demo` as `requester`. Open **Assistant** and choose the sample ₹1,000 invoice. Ask for a ₹1,000 credit, a ₹1,025 debit cap, a ₹25 fee cap and a specific future UTC deadline. Verify that the returned structured fields match the instruction and that review is required.
2. Enter “Show recent transaction history” in **Synthetic question**, then select **Ask FinTrace**. Verify that the response includes the transaction-history tool reference. Use the reference and the matching local data to distinguish tool calling from a prose-only answer.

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

The Free Render build also runs the existing native model fit and emits a `FINTRACE_ML_VERIFICATION` JSON line with held-out results. Record that line from a successful build to verify the native evaluation. The Windows runtime and the hosted fixture demo continue to use the existing application boundaries.

## GitHub and Render preparation

Use the authorized GitHub repository. Review staged filenames and content for credentials, local databases, virtual environments, caches, and backup files. Store service secrets through the hosting dashboard or the process environment.

1. In Render, choose **New → Blueprint**. Authorize the GitHub connection for the FinTrace repository and select the branch containing `render.yaml`.
2. Review the Blueprint before applying it. It must show one **Free** Python web service with no disk, database service or paid add-ons. Use the Blueprint's build command and `python -B app.py --public-demo` start command. Render supplies `PORT` and checks `/healthz`. The service generates its signing key. Keep `FINTRACE_AI_ENABLED=0` and `FINTRACE_SANDBOX_ENABLED=0` and leave integration credentials unset. [Render Blueprint plan](https://render.com/docs/blueprint-spec#plan)
3. Once the deploy is live, collect its HTTPS URL and the `FINTRACE_ML_VERIFICATION` line. Check `/healthz`, desktop and mobile navigation, the standalone engines, the integrated fixture, and session-scoped reset. Verify that cross-origin resets and requests to organization, assistant, payout and webhook endpoints are rejected.
4. Render’s Free filesystem is ephemeral, so anonymous SQLite demo records can reset on restart, spin-down, or redeploy. The first request after idle time may wait for a cold start. [Render Free web services](https://render.com/docs/free)

Use the hostname shown by Render in place of the example URL below. The browser script exercises both viewport sizes and creates and resets its own fixture session.

```powershell
$env:FINTRACE_BROWSER_PUBLIC = '1'
node tests/browser_smoke.cjs https://YOUR-SERVICE.onrender.com 'C:\Program Files\Google\Chrome\Application\chrome.exe'
```

The public mode serves fixture workflows only. Its anonymous session cookie is HttpOnly, Secure and SameSite Strict. Sessions expire after two hours, with 400 live sessions and 24 saved runs per session. Render's public instance uses a separate temporary database.
