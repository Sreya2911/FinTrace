"""Pure routing score arithmetic shared by routing and experiments."""
STRATEGIES = {
    "cost": {"cost": 8, "speed": 1, "reliability": 1, "risk": 1, "load": 1},
    "speed": {"cost": 1, "speed": 8, "reliability": 1, "risk": 3, "load": 1},
    "reliability": {"cost": 1, "speed": 1, "reliability": 8, "risk": 3, "load": 1},
    "balanced": {"cost": 3, "speed": 2, "reliability": 4, "risk": 4, "load": 2},
}


def percentile(values, percent):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, (len(ordered) * percent + 99) // 100 - 1)]


def score_options(options, weights):
    viable = [option for option in options if not option["reasons"]]
    if not viable:
        return []
    terms = ("cost", "speed", "reliability", "risk", "load")
    bounds = {key: (min(row["metrics"][key] for row in viable), max(row["metrics"][key] for row in viable))
              for key in ("cost", "speed")}
    for row in viable:
        components = {}
        for key in terms:
            raw = row["metrics"][key]
            if key in bounds:
                low, high = bounds[key]
                components[key] = (raw - low) / (high - low) if high > low else 0
            else:
                components[key] = raw
        row["score_components"] = components
        row["score"] = round(sum(components[key] * weights[key] for key in terms) / sum(weights.values()), 8)
    return sorted(viable, key=lambda row: (row["score"], row["metrics"]["cost"], row["code"]))
