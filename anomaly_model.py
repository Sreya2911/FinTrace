"""Reproducible Isolation Forest for reviewing synthetic payout observations."""
from functools import lru_cache
import importlib.util
import math
from random import Random
from statistics import median
import time

from ops_store import Problem
from routing_score import percentile

FEATURES = ("amount_paise", "fees_paise", "delivery_hours", "transactions_24h")
SEED = 8103
DATASET = "fintrace-synthetic-observations-v1"


@lru_cache(maxsize=1)
def runtime():
    if importlib.util.find_spec("sklearn") is None:
        return None, None, "Install the pinned Scikit-learn dependencies to enable this model."
    try:
        from sklearn import __version__
        from sklearn.ensemble import IsolationForest
    except (ImportError, OSError, ValueError) as error:
        reason = ("Windows Application Control blocked a compiled Scikit-learn module."
                  if "Application Control" in str(error) else "The compiled Scikit-learn runtime could not load.")
        return None, None, reason
    return IsolationForest, __version__, None


def available():
    return runtime()[0] is not None


def availability():
    model, version, reason = runtime()
    return {"available": model is not None, "version": version, "reason": reason}


def generate(count, seed, anomaly_fraction):
    rng = Random(seed)
    samples = []
    for index in range(count):
        amount = rng.randint(10000, 225000)
        fees = max(0, round(500 + amount * .006 + rng.gauss(0, 240)))
        duration = max(0.1, round(rng.lognormvariate(1.75, .44), 3))
        frequency = max(1, round(rng.lognormvariate(1.4, .46)))
        unusual = rng.random() < anomaly_fraction
        if unusual:
            mode = rng.randrange(4)
            if mode == 0:
                duration *= rng.uniform(2.1, 4.2)
            elif mode == 1:
                fees *= rng.uniform(1.4, 4)
            elif mode == 2:
                frequency += rng.randint(4, 15)
            else:
                amount *= rng.uniform(1.15, 3)
        samples.append(([round(amount), round(fees), round(duration, 3), frequency], int(unusual)))
    return samples


def _scores(model, rows):
    return [-float(score) for score in model.score_samples(rows)]


def _metrics(scores, labels, threshold):
    tp = fp = tn = fn = 0
    for score, label in zip(scores, labels):
        if score >= threshold:
            tp += label
            fp += 1 - label
        else:
            fn += label
            tn += 1 - label
    precision = tp / (tp + fp) if tp + fp else 0
    recall = tp / (tp + fn) if tp + fn else 0
    return {"precision": round(precision, 6), "recall": round(recall, 6),
            "f1": round(2 * precision * recall / (precision + recall), 6) if precision + recall else 0,
            "confusion_matrix": {"tn": tn, "fp": fp, "fn": fn, "tp": tp}}


@lru_cache(maxsize=1)
def fit():
    isolation_forest, version, problem = runtime()
    if isolation_forest is None:
        raise Problem(problem, 503)
    started = time.perf_counter()
    train = [row for row, _ in generate(1800, SEED, 0)]
    calibration = generate(600, SEED + 1, .12)
    evaluation = generate(1000, SEED + 2, .12)
    model = isolation_forest(n_estimators=120, max_samples=256, random_state=SEED, n_jobs=1)
    model.fit(train)
    cal_scores = _scores(model, [row for row, _ in calibration])
    cal_labels = [label for _, label in calibration]
    candidates = [percentile(cal_scores, q) for q in range(70, 100)]
    threshold = max(candidates, key=lambda cutoff: (_metrics(cal_scores, cal_labels, cutoff)["f1"], cutoff))
    eval_metrics = _metrics(_scores(model, [row for row, _ in evaluation]), [label for _, label in evaluation], threshold)
    reference = {}
    for idx, feature in enumerate(FEATURES):
        values = [row[idx] for row in train]
        reference[feature] = {"median": median(values), "p05": percentile(values, 5), "p95": percentile(values, 95)}
    metadata = {"dataset": DATASET, "scope": "labeled synthetic observations", "features": FEATURES, "seed": SEED,
                "split": {"train": len(train), "calibration": len(calibration), "evaluation": len(evaluation)},
                "split_seeds": [SEED, SEED + 1, SEED + 2], "threshold": threshold, "metrics": eval_metrics,
                "scikit_learn": version, "n_estimators": 120, "max_samples": 256,
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2)}
    return model, reference, metadata


def threshold_value(value, default):
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1:
        raise Problem("Anomaly threshold must be a number between 0 and 1")
    return value


def score_batch(rows, threshold=None):
    model, _, metadata = fit()
    values = _scores(model, rows)
    threshold = threshold_value(threshold, metadata["threshold"])
    return {"threshold": threshold, "scores": values, "flags": sum(value >= threshold for value in values)}


def score_record(report, frequency, threshold=None):
    exported = report["features"]
    row = [exported.get("observed_credit"), report["observed"].get("provider_charges"),
           exported.get("delivered_hours"), frequency]
    if any(value is None or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 for value in row):
        return {"status": "insufficient_evidence", "message": "Scoring requires observed credit, charges, delivery time, and prior count."}
    result = score_batch([row], threshold)
    _, reference, metadata = fit()
    context = {key: {**reference[key], "observed": value,
                     "outside_reference_range": not reference[key]["p05"] <= value <= reference[key]["p95"]}
               for key, value in zip(FEATURES, row)}
    return {"status": "flagged" if result["flags"] else "within_threshold", "score": round(result["scores"][0], 8),
            "threshold": result["threshold"], "context": context, "model": metadata["dataset"],
            "interpretation": "Statistical review signal independent of financial and intent verification."}
