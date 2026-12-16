"""Evaluate counterfactual route outcomes under the frozen original intent."""
from payroute import execute
from payreconcile import reconcile


def replay(intent, routes, chosen, outcomes, execution, recon):
    rows = []
    for provider in routes:
        row = {"provider": provider["id"], "eligible": provider["eligible"]}
        if provider["eligible"]:
            alternate = execution if provider["id"] == chosen["id"] else execute(
                intent, provider, outcomes[provider["id"]],
            )
            row.update({
                "execution": alternate, "reconciliation": reconcile(intent, provider, alternate),
                "extra_fee": provider["fee"] - chosen["fee"],
                "extra_charges": provider["charges"] - chosen["charges"],
            })
        else:
            row["reasons"] = provider["reasons"]
        rows.append(row)
    alternatives = [
        row for row in rows
        if row["eligible"]
        and row["provider"] != chosen["id"]
        and row["reconciliation"]["intent_status"] == "satisfied"
        and row["reconciliation"]["financial"] == "matched"
    ]
    best = None
    if execution["status"] == "unknown":
        message = "HOLD: verify original payment status. Alternative simulations are planning evidence only."
    elif recon["financial"] == "matched" and recon["intent_status"] == "satisfied":
        message = "The completed route satisfies the intent."
    elif alternatives:
        best = min(alternatives, key=lambda row: (
            row["extra_charges"], row["execution"]["hours"], row["provider"],
        ))
        message = (
            f"For this fixture, changing only the original route to Gateway {best['provider']} "
            "would satisfy all checks. Treat this as a counterfactual, with no retry authorized."
        )
    else:
        message = "No safe alternative in the simulated eligible routes. Investigate or obtain new human authorization."
    return rows, message, best
