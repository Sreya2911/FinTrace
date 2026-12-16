# FinTrace development guide

FinTrace is a portfolio sandbox for outbound vendor and supplier payments for businesses and FinTech teams. It demonstrates payment authorization, routing, settlement assurance, and simulation for software engineering and FinTech internship audiences, including Airpay.

Use synthetic INR data and fixtures. Use private organization mode on localhost for development and public fixture mode for a review deployment. External payout traffic is limited to the Cashfree sandbox and explicit finance opt-in. Keep actual credentials out of source and logs. Describe outcomes as simulated or provider-reported according to their source.

## Working agreement

- Read the implementation and [README.md](README.md) before changing behavior. Work from the owner's approved phase and preserve unrelated changes and existing SQLite history.
- Make changes through the normal Python, REST, and browser entry points. Preserve existing valid API inputs and stored history where possible. Explain intentional behavior changes and maintain regression coverage.
- Preserve the professional dark theme, responsive layout, accessible controls, and clear status messages. Prioritize features that demonstrate the actual payment workflow.
- Preserve the standard-library HTTP stack, SQLite, and plain HTML, CSS, and JavaScript. Use the pinned Scikit-learn dependencies and supported Python runtime for anomaly evaluation. Use Node.js for browser and frontend verification.
- Explain decisions in plain language. Keep examples, fixtures, and [REQUIREMENTS_TRACEABILITY.md](REQUIREMENTS_TRACEABILITY.md) current.

## Module boundaries

Keep the modular monolith. SpendControl, PayRoute, and PayReconcile work through both the standalone fixtures and the organization payout workflow. PaySim runs isolated experiments and retains historical replay through the legacy fixture interface.

| Component | Responsibility |
| --- | --- |
| `payment_values.py` | Exact money and time validation shared by the engines. |
| `spendcontrol.py` | Validate original intent and authorize the requested payment. |
| `payroute.py` | Rank eligible quotes and model synthetic attempt states and evidence. |
| `payreconcile.py` | Compare independent records and keep financial matching separate from intent verification. |
| `payreplay.py` | Compare eligible alternatives under frozen original authorization. |
| `engine.py` | Orchestrate the workflow and record state and audit transitions. |
| `app.py` | Serve HTTP, own SQLite persistence, and deduplicate simulation requests. |
| `ops_store.py`, `ops_api.py` | Additive migrations, server-side identities, scoped API, and audit persistence. |
| `payout_schemas.py`, `payout_governance.py` | Structured intent and authorization, invoice obligations, budgets, and verified mandates. |
| `payout_routing.py`, `routing_score.py` | Provider adapters and shared pure ranking arithmetic. |
| `payout_evidence.py` | Independent imports, matching, saved reports, and finance investigations. |
| `paysim.py` | Seeded comparison using isolated workload and provider assumptions. |
| `fintrace_assistant.py` | Redacted Gemini extraction and allowlisted organization-scoped tools. |
| `cashfree_sandbox.py`, `payout_polling.py` | Sandbox-only adapter, verified webhook hints, and durable lookup-only status recovery. |
| `anomaly_model.py`, `benchmarks.py` | Independent model splits and reproducible local benchmarks. |
| `public_demo.py` | Bounded, isolated anonymous fixture sessions. |
| `templates/`, `static/`, `samples/`, `tests/` | UI, synthetic evidence, and verification. |

## Payment invariants

- Keep financial arithmetic in integer paise. Parse decimal rupee input exactly and reject unsupported precision. Under the supported model, sender debit equals principal plus fee and tax. Beneficiary credit equals principal on a complete payout.
- Keep authorization, gateway expectations, and settlement observations distinct. Preserve input source and row provenance. An absent or ambiguous independent approval leaves intent unverified. An observed debit does not establish beneficiary credit.
- Preserve recipient, exact amount, total debit cap, and deadline across routing and replay. Treat a pre-submission failure with no transfer as eligible for failover only when another route fits the same approval. An ambiguous submission requires verification of the original attempt.
- Audit stages as executed, blocked, failed, or skipped with a reason. Keep stored historical records intact.
- Generate a simulation request key only for omission. Reject malformed supplied keys and same-key payload conflicts. Reuse the browser key after an uncertain response. Tests must cover concurrent deduplication.
- Derive organization and roles from server-side authentication. Never accept caller-supplied roles or organization IDs as authorization. Keep signing secrets outside source control.
- Persist the submission identifier before invoking an adapter. Keep full reservations for unresolved outcomes. Preserve immutable audit entries and append evidence references and investigation notes.
- Keep operational payout fixtures separate from PaySim experiments. Share deterministic scoring arithmetic. Label outcome assumptions, uncertainty, and evaluation results.
- Polling looks up existing submissions and never calls the submit operation. Cashfree statuses and signed callbacks cannot substitute for independent reconciliation evidence.
- Send only redacted synthetic information to Gemini. Keep execution, policy mutation, authorization and beneficiary verification outside the assistant tool allowlist.
- Run control tests at desktop and narrow widths and preserve the original database. Mark native runtime, sandbox credentials, and hosted infrastructure blockers explicitly.

## Run and verify

Run from the directory containing `app.py`.

```powershell
python -B app.py
python -B -W error::ResourceWarning -m unittest discover -s tests -v
node --check static/app.js
node --test tests/test_frontend.cjs
```

On Windows, use `py` or the interpreter's full path if needed. Use `--port` and `--db` for an isolated preview. Avoid modifying the existing database during testing. Verify the original eight scenarios and the pre-submission failure scenario through HTTP. For UI changes, verify the affected workflows at desktop and narrow widths.
