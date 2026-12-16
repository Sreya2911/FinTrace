# FinTrace synthetic benchmarks

The benchmark uses seed 42 for the synthetic workloads and runs inside one Python process. The Phase 4 repeat ran on Windows 26H2 (build 26300), CPython 3.14.10, and an Intel Core 5 120U with 12 logical processors. Each phase reports one elapsed-time sample per size. The Phase 3 record identifies Windows and Python 3.14.10.

Routing time includes generation of the evaluation workload, a separate 500-request tuning workload, and four strategies in both the normal and shared-outage scenarios. The strategies share evaluation inputs and simulated provider outcomes. The reconciliation timer includes constructing synthetic inputs and running the standalone exact CSV comparison in 1,000-row batches. Every 20th row is deliberately late. Timings exclude HTTP, SQLite persistence, external networks, and the native model. Use the elapsed times to reproduce this workload on another machine.

```powershell
& .\.venv-phase3\Scripts\python.exe -B benchmarks.py --sizes 1000 10000 50000
```

| Synthetic transactions | Phase 3 routing | Phase 4 routing | Phase 3 exact CSV | Phase 4 exact CSV | Financially matched | Late exceptions |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1,000 | 0.559 s | 0.4062 s | 0.216 s | 0.1105 s | 1,000 | 50 |
| 10,000 | 3.818 s | 3.0774 s | 1.169 s | 1.1193 s | 10,000 | 500 |
| 50,000 | 15.404 s | 14.7666 s | 6.358 s | 5.3736 s | 50,000 | 2,500 |

## Modeled routing outcomes

The Phase 4 repeat reproduced the counts and fees below for each strategy and scenario, with zero modeled routing deadline violations. Each cell lists successful payouts and modeled fees in paise.

| Scenario | Count | Fixed provider | Lowest cost | Reliability first | Adaptive |
| --- | ---: | ---: | ---: | ---: | ---: |
| normal | 1,000 | 915 / 915,000 | 987 / 1,029,500 | 987 / 1,502,500 | 988 / 1,947,500 |
| shared outage | 1,000 | 0 / 0 | 927 / 1,854,000 | 927 / 1,854,000 | 927 / 1,854,000 |
| normal | 10,000 | 9,125 / 9,125,000 | 9,874 / 10,297,500 | 9,876 / 14,997,000 | 9,877 / 19,517,000 |
| shared outage | 10,000 | 0 / 0 | 9,394 / 18,788,000 | 9,394 / 18,788,000 | 9,394 / 18,788,000 |
| normal | 50,000 | 45,557 / 45,557,000 | 49,418 / 51,580,000 | 49,440 / 75,068,500 | 49,439 / 97,662,500 |
| shared outage | 50,000 | 0 / 0 | 47,025 / 94,050,000 | 47,025 / 94,050,000 | 47,025 / 94,050,000 |

For 50,000 normal requests, adaptive delivered 21 more payments than lowest cost and incurred 46,082,500 more paise in modeled fees. Reliability-first delivered one more payment than adaptive and incurred 22,594,000 fewer paise in modeled fees. In the shared-network outage the three multi-provider strategies tied. These are outcomes of the selected fixture assumptions, not claims about actual settlement or costs.

## Isolation Forest evaluation

The existing Render Linux service ran the native model in its build. The operator provided the build log results for Scikit-learn **1.10.0** on `fintrace-synthetic-observations-v1`. The existing Isolation Forest used 120 estimators and up to 256 samples per tree. It fit on 1,800 synthetic normal observations, selected a threshold on a separate 600-observation calibration split, then evaluated once on 1,000 held-out synthetic observations. The split seeds were 8103, 8104 and 8105.

| Held-out metric | Result |
| --- | ---: |
| Precision | 0.348315 |
| Recall | 0.590476 |
| F1 | 0.438163 |
| Applied anomaly score threshold | 0.5266527914628243 |

| Actual label | Predicted normal | Predicted anomaly |
| --- | ---: | ---: |
| Normal | 779 true negatives | 116 false positives |
| Anomaly | 43 false negatives | 62 true positives |

Precision, recall and F1 agree with the confusion matrix. Only 62 of 178 flags were correct, and the model missed 43 of the 105 labeled anomalies. Predictive performance is weak even on this synthetic dataset. Keep flags as a manual review signal and keep financial and intent verdicts tied to independent evidence. Performance on real transactions is unknown.

The build logged `elapsed_ms=158.89` for the model fit, calibration, held-out evaluation and feature reference summaries in one process. Dedicated native scoring throughput has yet to be measured. Windows Application Control still blocks Scikit-learn's compiled `_isfinite` module locally (Code Integrity events 3033 and 3077).
