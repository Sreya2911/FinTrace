"""Isolated PaySim Monte Carlo experiments and the historical replay entry point."""
import csv
import io
import math
from random import Random
from statistics import mean, stdev

from ops_store import Problem, canonical, digest
from payment_values import rupees_to_paise
from payout_schemas import choices, identifier, integer, money
from payreplay import replay as historical_replay
from routing_score import STRATEGIES, percentile, score_options

SCENARIOS = (
    "normal", "primary_outage", "shared_outage", "traffic_spike", "fee_increase",
    "settlement_delays", "insufficient_funding", "ambiguous_timeout", "duplicate_requests",
    "unauthorized_agent", "policy_change", "new_provider",
)
COMPARE = ("fixed_provider", "lowest_cost", "reliability_first", "adaptive")
DEFAULTS = (
    {"code": "A", "fee": 1000, "delivery_hours": 10, "success": 94, "network": "rail-1"},
    {"code": "B", "fee": 1500, "delivery_hours": 5, "success": 98, "network": "rail-1"},
    {"code": "C", "fee": 2000, "delivery_hours": 3, "success": 97, "network": "rail-2"},
)
OUTCOMES = ("successful", "unsuccessful", "fees", "deadline_violations", "authorization_violations",
            "legitimate_rejected", "unauthorized_blocked", "duplicate_incidents", "reconciliation_exceptions",
            "unknown", "duplicate_requests_blocked")


def exact_amounts(history):
    if not history:
        return []
    if not isinstance(history, str) or len(history.encode()) > 125000:
        raise Problem("Historical simulation CSV is limited to 125,000 bytes")
    reader = csv.DictReader(io.StringIO(history), strict=True)
    if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames) or "amount" not in reader.fieldnames:
        raise Problem("Historical workload needs a unique amount header in rupees")
    amounts = []
    try:
        for row in reader:
            if len(amounts) >= 1000 or None in row or row["amount"] is None:
                raise Problem("Historical workload supports up to 1,000 valid rows")
            amounts.append(rupees_to_paise(row["amount"], "Historical amount", positive=True))
    except csv.Error as error:
        raise Problem(f"Malformed historical workload: {error}") from None
    if not amounts:
        raise Problem("Historical workload contains no amounts")
    return amounts


def configuration(data):
    scenarios = choices(data.get("scenarios", ["normal"]), "Simulation scenarios", SCENARIOS)
    source = data.get("providers", list(DEFAULTS))
    if not isinstance(source, list) or not 2 <= len(source) <= 8 or any(not isinstance(item, dict) for item in source):
        raise Problem("Simulation requires 2–8 synthetic provider assumptions")
    providers = []
    for item in source:
        low = integer(item.get("delivery_hours", 6), "Typical delivery hours", 1, 720)
        high = integer(item.get("delivery_tail", low * 2), "Tail delivery hours", low, 1440)
        fee, tax = money(item.get("fee"), "Fee"), money(item.get("tax", 0), "Tax")
        failure_fee = money(item.get("failure_fee", 0), "Non-transfer attempt charge")
        if failure_fee > fee + tax:
            raise Problem("Non-transfer charge exceeds quoted charges")
        providers.append({
            "code": identifier(item.get("code"), "Provider"),
            "network": identifier(item.get("network", "independent"), "Network"),
            "fee": fee, "tax": tax, "failure_fee": failure_fee,
            "success": integer(item.get("success", 95), "Success percent", 0, 100),
            "outage": integer(item.get("outage", 1), "Outage percent", 0, 100),
            "latency": integer(item.get("latency", 150), "Response latency", 1, 60000),
            "delivery_hours": low, "delivery_tail": high,
            "funding": money(item.get("funding", 300_000_000), "Simulated funding"),
            "capacity": integer(item.get("capacity", 10), "Capacity", 1, 10000),
        })
    if len({provider["code"] for provider in providers}) != len(providers):
        raise Problem("Repeated simulated provider code")
    if "new_provider" in scenarios:
        if any(provider["code"] == "new-provider" for provider in providers):
            raise Problem("The new-provider scenario reserves the code new-provider")
        providers.append({**providers[-1], "code": "new-provider", "fee": 800, "network": "new-network",
                          "success": 92, "delivery_hours": 4, "delivery_tail": 16})
    minimum = money(data.get("amount_min", 25000), "Minimum amount", True)
    maximum = money(data.get("amount_max", 125000), "Maximum amount", True)
    if minimum > maximum:
        raise Problem("Amount bounds are reversed")
    custom = data.get("weights", STRATEGIES["balanced"])
    if not isinstance(custom, dict) or set(custom) != set(STRATEGIES["balanced"]):
        raise Problem("Weights must cover cost, speed, reliability, risk and load")
    weights = {key: integer(value, key, 0, 10) for key, value in custom.items()}
    if not sum(weights.values()):
        raise Problem("At least one routing weight is required")
    distribution = data.get("distribution", "uniform")
    if distribution not in ("uniform", "triangular", "historical"):
        raise Problem("Unsupported amount distribution")
    history = exact_amounts(data.get("historical_csv"))
    if distribution == "historical" and not history:
        raise Problem("Upload historical amounts for this distribution")
    if distribution == "historical" and len(history) < 4:
        raise Problem("Historical simulation needs at least four amounts for tuning and evaluation")
    return {
        "seed": integer(data.get("seed", 42), "Seed", 0, 2**32 - 1),
        "volume": integer(data.get("volume", 100), "Transactions", 1, 1000),
        "repeats": integer(data.get("repeats", 5), "Repeated runs", 1, 30),
        "deadline": integer(data.get("deadline", 24), "Deadline", 1, 720),
        "agent_limit": money(data.get("agent_limit", 120000), "Agent spending cap", True),
        "fee_cap": money(data.get("fee_cap", 3000), "Cumulative charge cap"),
        "volume_budget": money(data.get("budget", 30_000_000), "Simulated budget", True),
        "retry": integer(data.get("retry", 2), "Attempts", 1, 3),
        "retry_backoff_ms": integer(data.get("retry_backoff_ms", 200), "Retry delay", 0, 30000),
        "network_outage": integer(data.get("network_outage", 1), "Correlated outage percent", 0, 100),
        "amount_min": minimum, "amount_max": maximum, "providers": providers, "scenarios": scenarios,
        "distribution": distribution, "historical_amounts": history, "weights": weights,
    }


def workload(config, scenario, seed, sample):
    rng = Random(seed)
    providers = config["providers"]
    volume = config["volume"] * (2 if scenario == "traffic_spike" else 1)
    history = config["historical_amounts"]
    split = max(1, len(history) // 3)
    profile = history[:split] if sample == "tuning" else history[split:]
    jobs = []
    clock = 0
    for index in range(volume):
        if config["distribution"] == "historical":
            amount = rng.choice(profile)
        elif config["distribution"] == "triangular":
            amount = round(rng.triangular(config["amount_min"], config["amount_max"], config["amount_min"]))
        else:
            amount = rng.randint(config["amount_min"], config["amount_max"])
        clock += rng.randrange(0, 12) if scenario == "traffic_spike" else rng.randrange(80, 320)
        agent = rng.random() < (0.65 if scenario == "unauthorized_agent" else 0.2)
        network_draws = {name: rng.random() for name in sorted({provider["network"] for provider in providers})}
        draws = {
            provider["code"]: [(rng.random(), rng.random(), rng.random(), rng.random(), rng.random())
                               for _ in range(config["retry"])] for provider in providers
        }
        job = {"key": index, "amount": amount, "arrival": clock, "agent": agent, "draws": draws,
               "network_draws": network_draws, "policy_changed": scenario == "policy_change" and index >= volume // 2}
        jobs.append(job)
        if scenario == "duplicate_requests" and index % 4 == 0:
            jobs.append(job)
    return jobs


def _simulate(config, scenario, strategy, jobs, weights):
    primary = config["providers"][0]["code"]
    network = config["providers"][0]["network"]
    providers = [item for item in config["providers"] if item["code"] != "new-provider" or scenario == "new_provider"]
    accounts = {item["code"]: item["funding"] // 20 if scenario == "insufficient_funding" else item["funding"]
                for item in providers}
    utilization = {item["code"]: 0 for item in providers}
    busy = {item["code"]: [] for item in providers}
    counts = dict.fromkeys(OUTCOMES, 0)
    seen = set()
    completed = set()
    latency_values, delivery_values = [], []
    budget = config["volume_budget"]

    for job in jobs:
        key = job["key"]
        if key in seen:
            counts["duplicate_requests_blocked"] += 1
            continue
        seen.add(key)
        amount = job["amount"]
        agent_limit = config["agent_limit"] // (2 if job["policy_changed"] else 1)
        if job["agent"] and amount > agent_limit:
            counts["unauthorized_blocked"] += 1
            continue
        authorized = amount + config["fee_cap"] <= budget
        if not authorized:
            counts["legitimate_rejected"] += 1
            counts["unsuccessful"] += 1
            continue
        used = set()
        funds_held = 0
        attempt_fees = 0
        now = job["arrival"]
        for attempt_index in range(config["retry"]):
            options = []
            for provider in providers:
                code = provider["code"]
                charges = provider["fee"] + provider["tax"]
                if scenario == "fee_increase" and code == primary:
                    charges += 1800
                outage = ((scenario == "primary_outage" and code == primary)
                          or (scenario == "shared_outage" and provider["network"] == network)
                          or job["network_draws"][provider["network"]] * 100 < config["network_outage"]
                          or job["draws"][code][attempt_index][0] * 100 < provider["outage"])
                busy[code] = [until for until in busy[code] if until > now]
                estimate = provider["delivery_hours"] * (2 if scenario == "settlement_delays" else 1)
                infeasible = (code in used or outage or amount + charges > accounts[code]
                              or charges + attempt_fees > config["fee_cap"]
                              or len(busy[code]) >= provider["capacity"] or estimate > config["deadline"]
                              or (strategy == "fixed_provider" and code != primary))
                tail = provider["delivery_tail"] * (2 if scenario == "settlement_delays" else 1)
                options.append({"code": code, "reasons": ["constraint"] if infeasible else [], "provider": provider,
                                "estimated": estimate, "tail": tail,
                                "metrics": {"cost": charges, "speed": estimate, "reliability": 1 - provider["success"] / 100,
                                            "risk": max(0, (tail - config["deadline"]) / max(1, tail)),
                                            "load": len(busy[code]) / provider["capacity"]}})
            if strategy == "lowest_cost":
                ranked = sorted((row for row in options if not row["reasons"]), key=lambda row: (row["metrics"]["cost"], row["code"]))
            elif strategy == "reliability_first":
                ranked = sorted((row for row in options if not row["reasons"]), key=lambda row: (row["metrics"]["reliability"], row["code"]))
            else:
                ranked = score_options(options, weights)
            if not ranked:
                counts["unsuccessful"] += 1
                counts["legitimate_rejected"] += int(not used)
                break
            selected = ranked[0]
            provider = selected["provider"]
            code = provider["code"]
            used.add(code)
            _, success, latency, delivery, ambiguity = job["draws"][code][attempt_index]
            response = round(provider["latency"] * (0.75 + latency))
            busy[code].append(now + response)
            now += response
            utilization[code] += 1
            if scenario == "ambiguous_timeout" and ambiguity < 0.20:
                funds_held = amount + config["fee_cap"]
                accounts[code] -= amount + selected["metrics"]["cost"]
                counts["unknown"] += 1
                counts["unsuccessful"] += 1
                counts["reconciliation_exceptions"] += 1
                break
            if success * 100 < provider["success"]:
                actual = selected["estimated"] + (selected["tail"] - selected["estimated"]) * delivery
                fees = selected["metrics"]["cost"]
                funds_held = amount + fees + attempt_fees
                accounts[code] -= amount + fees
                counts["fees"] += fees
                counts["authorization_violations"] += int(fees + attempt_fees > config["fee_cap"] or funds_held > budget)
                counts["duplicate_incidents"] += int(key in completed)
                completed.add(key)
                counts["successful"] += 1
                counts["deadline_violations"] += int(actual > config["deadline"])
                counts["reconciliation_exceptions"] += int(actual > config["deadline"])
                delivery_values.append(actual)
                break
            failed_charge = provider["failure_fee"]
            accounts[code] -= failed_charge
            attempt_fees += failed_charge
            funds_held = attempt_fees
            counts["fees"] += failed_charge
            now += config["retry_backoff_ms"] * (attempt_index + 1)
            if attempt_index + 1 == config["retry"]:
                counts["unsuccessful"] += 1
        budget -= funds_held
        if used:
            latency_values.append(now - job["arrival"])
    return {
        **counts, "provider_utilization": utilization,
        "latency_ms": {"mean": round(mean(latency_values), 2) if latency_values else None,
                       "p50": percentile(latency_values, 50), "p95": percentile(latency_values, 95)},
        "delivery_hours": {"mean": round(mean(delivery_values), 2) if delivery_values else None,
                           "p50": percentile(delivery_values, 50), "p95": percentile(delivery_values, 95)},
    }


def compare(data):
    config = configuration(data)
    if config["volume"] * config["repeats"] * len(config["scenarios"]) > 40000:
        raise Problem("Reduce volume, repetitions, or scenarios to keep the experiment within 40,000 workload rows")
    base_seed = config["seed"]
    results = {}
    for scenario in config["scenarios"]:
        seed = base_seed * 1000003 + SCENARIOS.index(scenario) * 10000
        tuning_jobs = workload(config, scenario, seed + 10, "tuning")
        alternatives = [config["weights"], STRATEGIES["speed"], STRATEGIES["reliability"]]
        adaptive_weights = min(alternatives, key=lambda weights: (
            lambda result: (result["unsuccessful"] + result["deadline_violations"], result["fees"])
        )(_simulate(config, scenario, "adaptive", tuning_jobs, weights)))
        evaluation = [workload(config, scenario, seed + 100 + index, "evaluation") for index in range(config["repeats"])]
        strategies = {}
        for strategy in COMPARE:
            runs = [_simulate(config, scenario, strategy, jobs, adaptive_weights) for jobs in evaluation]
            means = {metric: round(mean(run[metric] for run in runs), 2) for metric in OUTCOMES}
            success = [run["successful"] for run in runs]
            interval = 1.96 * stdev(success) / math.sqrt(len(success)) if len(success) > 1 else None
            strategies[strategy] = {"means": means, "runs": runs, "success_mean_95pct_approx":
                                    [round(max(0, mean(success) - interval), 2), round(min(config["volume"] * (2 if scenario == "traffic_spike" else 1), mean(success) + interval), 2)]
                                    if interval is not None else None}
        results[scenario] = {"adaptive_weights": adaptive_weights, "strategies": strategies,
                             "tuning_fingerprint": digest(canonical(tuning_jobs)),
                             "evaluation_fingerprints": [digest(canonical(jobs)) for jobs in evaluation]}
    return {"mode": "isolated synthetic experiment", "assumptions": config, "results": results,
            "method": "Shared seeded workload and per-provider outcomes; adaptive tuning uses a separate sample."}
