"""Reproducible local compute benchmark. Payout and evidence inputs are synthetic."""
import argparse
import json
import platform
import time

from anomaly_model import availability, fit, generate, score_batch
from payreconcile import reconcile_csv
from paysim import COMPARE, STRATEGIES, _simulate, configuration, workload


def elapsed(start):
    return round(time.perf_counter() - start, 4)


def evidence_benchmark(count):
    start = time.perf_counter()
    matched = exceptions = 0
    for offset in range(0, count, 1000):
        refs = [f"T{index}" for index in range(offset, min(offset + 1000, count))]
        quote = "reference,recipient,expected_credit,expected_debit,principal,fee,tax\n"
        receipt = "reference,recipient,credit,debit,settlement_hours,principal,fee,tax\n"
        approvals = "reference,recipient,amount,max_debit,deadline_hours\n"
        quote += "\n".join(f"{ref},Vendor,1000,1010,1000,10,0" for ref in refs)
        receipt += "\n".join(f"{ref},Vendor,1000,1010,{48 if index % 20 == 0 else 12},1000,10,0"
                             for index, ref in enumerate(refs))
        approvals += "\n".join(f"{ref},Vendor,1000,1020,24" for ref in refs)
        result = reconcile_csv(quote, receipt, approvals)
        matched += result["summary"]["matched"]
        exceptions += result["summary"]["exceptions"]
    return {"seconds": elapsed(start), "matched": matched, "exceptions": exceptions,
            "boundary": "standalone exact CSV reconciliation in 1,000-row batches"}


def run(count, seed):
    config = configuration({"seed": seed, "repeats": 1})
    # The CLI measures large workloads locally. The HTTP experiment cap remains unchanged.
    config["volume"] = count
    config["volume_budget"] = count * 180000
    for provider in config["providers"]:
        provider["funding"] = count * 180000
    start = time.perf_counter()
    tuning = workload({**config, "volume": 500}, "normal", seed + 1, "tuning")
    weights = min(STRATEGIES.values(), key=lambda candidate: (
        lambda metrics: (metrics["unsuccessful"] + metrics["deadline_violations"], metrics["fees"])
    )(_simulate(config, "normal", "adaptive", tuning, candidate)))
    scenarios = {}
    for index, scenario in enumerate(("normal", "shared_outage")):
        evaluation = workload(config, scenario, seed + 100 + index, "evaluation")
        strategies = {}
        for strategy in COMPARE:
            strategy_start = time.perf_counter()
            summary = _simulate(config, scenario, strategy, evaluation, weights)
            strategies[strategy] = {"seconds": elapsed(strategy_start), "successful": summary["successful"],
                                    "modeled_fees_paise": summary["fees"], "deadline_violations": summary["deadline_violations"]}
        scenarios[scenario] = strategies
    routing_seconds = elapsed(start)
    evidence = evidence_benchmark(count)
    ml = availability()
    if ml["available"]:
        rows = [row for row, _ in generate(count, seed + 10000, .12)]
        model_start = time.perf_counter()
        scores = score_batch(rows)
        ml = {"seconds": elapsed(model_start), "flags": scores["flags"]}
    return {"transactions": count, "routing_seconds": routing_seconds, "routing": scenarios,
            "reconciliation": evidence, "anomalies": ml}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sizes", nargs="+", type=int, choices=(1000, 10000, 50000), default=[1000, 10000, 50000])
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    model = fit()[2] if availability()["available"] else availability()
    print(json.dumps({"python": platform.python_version(), "platform": platform.system(), "seed": args.seed,
                      "model": model, "results": [run(size, args.seed) for size in args.sizes]}, indent=2))


if __name__ == "__main__":
    main()
