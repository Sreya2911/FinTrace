# FinTrace

**Intelligent Payment Operations & Assurance Platform**

FinTrace models outbound supplier payments from authorization through routing and independent settlement verification. The modular monolith makes it possible to investigate cases where the amounts match but the original approval was still violated.

![Python](https://img.shields.io/badge/Python-3776AB?logo=python&logoColor=white) ![JavaScript](https://img.shields.io/badge/JavaScript-F7DF1E?logo=javascript&logoColor=black) ![SQLite](https://img.shields.io/badge/SQLite-003B57?logo=sqlite&logoColor=white) ![Render](https://img.shields.io/badge/Render-000000?logo=render&logoColor=white)

[![Foundational release](https://img.shields.io/badge/Foundational-v1.0.0-2ea44f?style=flat-square)](https://github.com/Sreya2911/FinTrace/releases/tag/v1.0.0)

[![Main CI](https://github.com/Sreya2911/FinTrace/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Sreya2911/FinTrace/actions/workflows/ci.yml?query=branch%3Amain) [![Develop CI](https://github.com/Sreya2911/FinTrace/actions/workflows/ci.yml/badge.svg?branch=develop)](https://github.com/Sreya2911/FinTrace/actions/workflows/ci.yml?query=branch%3Adevelop)

[Open the live demo](https://fintrace-hg7i.onrender.com/) · [Service health](https://fintrace-hg7i.onrender.com/healthz) · [Setup and deployment](DEPLOYMENT.md)

![FinTrace overview showing matched amounts and a missed settlement deadline](docs/readme-images/overview.png)

The public demo uses synthetic fixtures in isolated browser sessions. Free Render instances can take time to wake from idle. Anonymous SQLite history can reset on restart or redeploy. If an open page loses its session, reset or reload the demo before explicitly starting a new run.

## Core modules

| Module | What it does |
| --- | --- |
| SpendControl | Checks beneficiary, exact amounts, policy and budget limits. An independent approval creates a signed payment mandate. |
| PayRoute | Ranks eligible providers under the mandate, records attempts, and distinguishes confirmed failure from an unknown outcome. |
| PayReconcile | Matches independent financial evidence and verifies it against the original payment intent. |
| PaySim | Compares four routing strategies across 12 stress scenarios. Historical PayReplay evaluates alternatives under the original authorization. |

```mermaid
flowchart LR
    UI[HTML, CSS and JavaScript] --> API[Python REST API]
    API --> S[SpendControl]
    S -->|Signed mandate| R[PayRoute]
    R -->|Recorded attempts| C[PayReconcile]
    E[Independent evidence] --> C
    C --> P[PaySim and PayReplay]
    API --> DB[(SQLite)]
    API --> A[Scoped private Gemini and anomaly review]
```

A requester creates an invoice-backed draft. An approver signs the mandate and reserves the budget. Finance compares eligible routes and runs the synthetic payment. Reconciliation verifies the recorded debit, beneficiary credit and settlement timing against independent evidence. The audit trail retains decisions and outcomes.

## Demonstrations

Captured with Chromium using an isolated synthetic database. Each image is a 1920 × 1080 Chromium viewport capture at device scale 1.

<details open>
<summary>Authorization and routing</summary>

**SpendControl approves a ₹1,000 credit to Supplier One within a ₹1,020 debit cap and 24-hour deadline.**

![Approved synthetic authorization](docs/readme-images/spendcontrol.png)

**Changing the requested beneficiary blocks the authorization.**

![Blocked synthetic request](docs/readme-images/authorization-rejected.png)

**Finance compares three eligible providers using cost ranking for the approved ₹1,000 invoice.**

![Ranked providers and quote estimates](docs/readme-images/payroute.png)

**Gateway A confirms failure before submission. The same approval permits safe failover to Gateway B.**

![Synthetic pre-submission failure and safe failover](docs/readme-images/routing-failure.png)

</details>

<details>
<summary>Reconciliation and strategy simulation</summary>

**The built-in CSV samples show two financial matches, five exceptions and two intent violations.**

![Reconciliation with expanded evidence](docs/readme-images/payreconcile.png)

**The shared-network outage experiment compares fixed, lowest-cost, reliability-first and adaptive routing with seed 42.**

![Four simulated routing strategies under a shared-network outage](docs/readme-images/paysim.png)

**The ₹1,000 sample invoice progresses through requester, approver and finance, followed by independent evidence reconciliation.**

![Completed synthetic payment and audit trail](docs/readme-images/integrated-workflow.png)

</details>

## Private AI and anomaly review

- **Gemini live verified locally.** The operator verified gemini-3.5-flash-lite authentication, structured extraction, and application-aware function calling. Populated transaction-history retrieval was subsequently verified through genuine Gemini API calls for two requesters and a finance identity, using disposable synthetic records. Exact tool payloads, structured evidence references, access isolation, and preservation of payment state were verified. All three generated responses were manually reviewed. FinTrace defines eight scoped backend tools, redacts instructions, and requires human review before draft submission.
- **Isolation Forest evaluated on Render Linux.** Scikit-learn 1.10.0 used 1,800 training, 600 calibration and 1,000 held-out synthetic observations. Features are amount, fees, delivery delay and 24-hour transaction count. Precision was **34.83%**, recall **59.05%**, and F1 **43.82%**. The model recorded 62 true positives, 779 true negatives, 116 false positives and 43 false negatives. The build logged 158.89 ms for fit, calibration and evaluation. Flags are weak manual review signals, independent of financial verdicts. [Full evaluation](BENCHMARKS.md#isolation-forest-evaluation)
- **Cashfree Payouts V2 sandbox implemented and mock-tested.** Live sandbox verification is pending. The public deployment denies external AI, external payouts and webhook operations.

![Isolation Forest held-out evaluation on Render Linux](docs/readme-images/anomaly-detection.png)

## Performance and reliability

| In-process synthetic benchmark | Phase 4 result |
| --- | ---: |
| Exact CSV reconciliation, 50,000 records | 5.37 s, about 9,300 records/s |
| Routing comparison, 50,000 requests | 14.77 s |
| Financial matches / late exceptions | 50,000 / 2,500 |

These timings exclude HTTP, SQLite persistence and provider calls. Local regression checks recorded 90 Python tests passed, one native model skip, and three JavaScript tests passed. Hosted desktop and mobile checks covered the modules, integrated scenarios and session reset. [Benchmark methodology](BENCHMARKS.md) · [Verification evidence](REQUIREMENTS_TRACEABILITY.md)

Role-based access and organization scoping constrain each operation. Versioned HMAC-SHA256 mandates bind verified beneficiaries and payment caps. Atomic reservations and idempotent execution protect against duplicate use. Uncertain attempts retain reservations and recover through lookup of the original reference. Webhooks are signature-verified in the private sandbox integration. Credentials are configured through the process environment.

## Run locally

The stack uses Python, SQLite, REST APIs, HTML5, CSS3 and JavaScript. Python 3.14 is used for the pinned optional Scikit-learn runtime. Node.js supports frontend checks.

```powershell
py -3.14 -m venv .venv-phase3
& .\.venv-phase3\Scripts\python.exe -m pip install -r requirements.txt
& .\.venv-phase3\Scripts\python.exe -B app.py --host 127.0.0.1 --port 8011 --db fintrace-readme-local.db
```

Open [localhost:8011](http://127.0.0.1:8011). See the [deployment guide](DEPLOYMENT.md) for the organization demo, masked private credential setup, and the existing Render configuration.

FinTrace is an educational portfolio project. Use synthetic data only. Production payment processing, compliance assurance and real-world fraud detection are outside its scope. Windows Application Control can block the optional native Scikit-learn module.
