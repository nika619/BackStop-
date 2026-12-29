import math
from datetime import datetime
from pathlib import Path

from scipy import stats
from sqlmodel import Session, SQLModel, create_engine

from backstop.diagnose.classifier import classify
from backstop.eval.baselines import run_ceiling, run_do_nothing, run_retry_all_3x
from backstop.eval.generator import generate
from backstop.eval.simulator import SimulationMetrics, simulate_case_outcome
from backstop.execute.executor import execute
from backstop.models import Action, Case, PaymentEvent, RootCause
from backstop.planner.planner import plan
from backstop.policy.engine import PolicyContext, evaluate


def compute_incremental_lift(treatment_recovered: int, treatment_total: int, control_recovered: int, control_total: int) -> dict:
    """
    Compute two-proportion z-test and 95% confidence interval for incremental recovery lift.
    """
    if treatment_total == 0 or control_total == 0:
        return {"lift_pp": 0.0, "ci_95_lower": 0.0, "ci_95_upper": 0.0, "p_value": 1.0, "z_score": 0.0}

    p1 = treatment_recovered / treatment_total
    p2 = control_recovered / control_total

    lift_pp = (p1 - p2) * 100.0

    # Pooled standard error for hypothesis testing
    pooled_p = (treatment_recovered + control_recovered) / (treatment_total + control_total)
    se_pooled = math.sqrt(pooled_p * (1 - pooled_p) * ((1 / treatment_total) + (1 / control_total)))
    z_score = (p1 - p2) / se_pooled if se_pooled > 0 else 0.0
    p_value = 2 * (1 - stats.norm.cdf(abs(z_score))) if se_pooled > 0 else 1.0

    # Unpooled standard error for confidence interval
    se_diff = math.sqrt((p1 * (1 - p1) / treatment_total) + (p2 * (1 - p2) / control_total))
    ci_lower = ((p1 - p2) - 1.96 * se_diff) * 100.0
    ci_upper = ((p1 - p2) + 1.96 * se_diff) * 100.0

    return {
        "lift_pp": round(lift_pp, 2),
        "ci_95_lower": round(ci_lower, 2),
        "ci_95_upper": round(ci_upper, 2),
        "p_value": p_value,
        "z_score": round(z_score, 3),
    }


def run_backstop_evaluation(cases: list[dict]) -> SimulationMetrics:
    """Run full Backstop revenue recovery pipeline across batch cases."""
    # Use in-memory SQLite for high performance evaluation
    engine = create_engine("sqlite:///:memory:", echo=False)
    SQLModel.metadata.create_all(engine)

    metrics = SimulationMetrics(strategy_name="Backstop")
    ctx = PolicyContext(agent_enabled=True, dry_run=True)

    with Session(engine) as session:
        for raw in cases:
            metrics.total_cases += 1
            is_control = raw.get("cohort_arm") == "control"
            if is_control:
                metrics.control_cases += 1
            else:
                metrics.treatment_cases += 1

            # Build in-memory event and case records
            event = PaymentEvent(
                event_id=raw["event_id"],
                payment_id=raw["payment_id"],
                order_id=raw["order_id"],
                customer_ref=raw["customer_ref"],
                amount_paise=raw["amount_paise"],
                currency=raw.get("currency", "INR"),
                method=raw.get("method", "card"),
                error_reason=raw.get("error_reason"),
                error_source=raw.get("error_source"),
                error_step=raw.get("error_step"),
                error_description=raw.get("error_description"),
                failed_at=datetime.fromisoformat(raw["failed_at"]),
                is_recurring=raw.get("is_recurring", False),
                mandate_category=raw.get("mandate_category"),
                raw=raw,
            )

            root_cause, confidence, _ = classify(event)
            case = Case(
                payment_event_id=event.id,
                payment_id=event.payment_id,
                customer_ref=event.customer_ref,
                root_cause=root_cause,
                cause_confidence=confidence,
                cohort_arm=raw.get("cohort_arm", "treatment"),
            )

            # Evaluate Policy Pre-Gate
            now_dt = event.failed_at
            verdict = evaluate(case, event, ctx, now_dt)

            # Planner (LLM or deterministic fallback inside permitted set)
            chosen_action, plan_details = plan(case, event, verdict.permitted)

            # Execute via 5-wall Gated Executor
            outcome = execute(chosen_action, case, event, ctx, session, now_dt, params=plan_details)

            # Check for policy compliance
            is_compliant = (outcome.status != "blocked" and chosen_action in verdict.permitted)
            if not is_compliant:
                metrics.policy_violations += 1

            if root_cause in {RootCause.RISK_DECLINE} and chosen_action not in (Action.ESCALATE_HUMAN, Action.NO_ACTION):
                metrics.hard_stops_auto_actioned += 1

            # Simulate outcome
            recovered, paise, rec_time, contacts = simulate_case_outcome(
                raw, chosen_action, root_cause, is_policy_compliant=is_compliant, policy_violations_count=0
            )

            if not is_control:
                metrics.treated_decisions.append((raw, chosen_action, root_cause, is_compliant))
            metrics.total_contacts_sent += contacts
            if recovered:
                metrics.recovered_count += 1
                metrics.gross_recovered_paise += paise
                metrics.recovery_times_hours.append(rec_time)
                if is_control:
                    metrics.control_recovered_count += 1
                    metrics.control_recovered_paise += paise
                else:
                    metrics.treatment_recovered_count += 1
                    metrics.treatment_recovered_paise += paise

    return metrics


def run_full_benchmark(n: int = 1000, seed: int = 20260901) -> dict:
    """Execute complete 3-way benchmark: Do Nothing vs Retry-All 3x vs Backstop."""
    cases = generate(n=n, seed=seed)

    do_nothing = run_do_nothing(cases)
    retry_all = run_retry_all_3x(cases)
    backstop = run_backstop_evaluation(cases)

    # Every strategy sees the same cases with the same random draws, so the exact incremental
    # revenue is the difference from doing nothing on those cases.
    incremental_inr = max(0, backstop.gross_recovered_inr - do_nothing.gross_recovered_inr)

    # What a merchant could measure in production: treated cases against the 20% holdout.
    lift_stats, retry_lift_stats = (
        compute_incremental_lift(m.treatment_recovered_count, m.treatment_cases, m.control_recovered_count, m.control_cases)
        for m in (backstop, retry_all)
    )

    return {
        "n": n,
        "seed": seed,
        "do_nothing": do_nothing,
        "retry_all": retry_all,
        "backstop": backstop,
        "lift_stats": lift_stats,
        "retry_lift_stats": retry_lift_stats,
        "incremental_inr": incremental_inr,
    }


def run_sensitivity(cases: list[dict], backstop: SimulationMetrics) -> list[dict]:
    """
    Recovery rate on the treated cases as the assumed uplift shrinks from 100% to nothing.
    Replays Backstop's recorded decisions, so the planner (and any paid Gemini call) runs only once.
    """
    decisions = backstop.treated_decisions
    organic = run_do_nothing(cases).treatment_recovery_rate
    return [
        {
            "uplift_scale": scale,
            "do_nothing": organic,
            "retry_all": run_retry_all_3x(cases, uplift_scale=scale).treatment_recovery_rate,
            "retry_all_no_penalty": run_retry_all_3x(cases, uplift_scale=scale, violation_factor=1.0).treatment_recovery_rate,
            "backstop": sum(simulate_case_outcome(*d, uplift_scale=scale)[0] for d in decisions) / max(1, len(decisions)),
            "ceiling": run_ceiling(cases, uplift_scale=scale).treatment_recovery_rate,
        }
        for scale in (1.0, 0.5, 0.25, 0.0)
    ]


def generate_report_text(benchmark: dict, sensitivity: list[dict]) -> str:
    """Format benchmark results into the plain-text evidence file."""
    dn, ra, bs = benchmark["do_nothing"], benchmark["retry_all"], benchmark["backstop"]
    ls, rls = benchmark["lift_stats"], benchmark["retry_lift_stats"]
    organic, ceiling = sensitivity[0]["do_nothing"], sensitivity[0]["ceiling"]

    def pct(x: float) -> str:
        return f"{x * 100:.1f}%"

    def holdout(x: dict) -> str:
        return f"{x['lift_pp']:+.1f} pp [{x['ci_95_lower']:+.1f}, {x['ci_95_upper']:+.1f}]"

    def row(label: str, *cells: object) -> str:
        return f"| {label:<36} |" + "".join(f" {c!s:<24} |" for c in cells)

    def same_case_lift(m: SimulationMetrics) -> str:
        return f"{(m.treatment_recovery_rate - dn.treatment_recovery_rate) * 100:+.1f} pp"

    lines = [
        "BACKSTOP REVENUE RECOVERY EVALUATION",
        f"Seeded synthetic benchmark (N={benchmark['n']:,}, seed={benchmark['seed']}), rule-based planner unless GEMINI_API_KEY is set",
        "Recovery rates and uplifts are assumptions (backstop/eval/generator.py), not measurements of real payments.",
        "",
        row("Metric", "Do nothing", "Retry-all x3", "Backstop"),
        "|" + "-" * 38 + ("|" + "-" * 26) * 3 + "|",
        row("Cases (treated / holdout)", *(f"{m.treatment_cases} / {m.control_cases}" for m in (dn, ra, bs))),
        row("Recovery rate, all cases", *(pct(m.recovery_rate) for m in (dn, ra, bs))),
        row("Recovery rate, treated cases", *(pct(m.treatment_recovery_rate) for m in (dn, ra, bs))),
        row("Lift over doing nothing, same cases", "-", same_case_lift(ra), same_case_lift(bs)),
        row("Lift over the holdout (95% CI)", "-", holdout(rls), holdout(ls)),
        row("Gross recovered", *(f"₹{m.gross_recovered_inr:,.2f}" for m in (dn, ra, bs))),
        row("Incremental over doing nothing", "-", f"₹{ra.gross_recovered_inr - dn.gross_recovered_inr:,.2f}", f"₹{benchmark['incremental_inr']:,.2f}"),
        row("Customer messages sent", *(f"{m.total_contacts_sent:,}" for m in (dn, ra, bs))),
        row("Messages per ₹1,000 recovered", *(f"{m.contacts_per_thousand_inr:.2f}" for m in (dn, ra, bs))),
        row("Policy violations", *(m.policy_violations for m in (dn, ra, bs))),
        row("Hard-stop cases auto-actioned", *(m.hard_stops_auto_actioned for m in (dn, ra, bs))),
        row("Median time to recovery", *(f"{m.median_recovery_time_hours:.1f}h" for m in (dn, ra, bs))),
        "",
        "HOW MUCH DEPENDS ON THE ASSUMED UPLIFT (recovery rate, treated cases)",
        row("Uplift assumed", "Do nothing", "Retry-all x3", "Retry-all, no penalty*") + f" {'Backstop':<9} | {'Ceiling**':<9} |",
        *(
            row(f"{x['uplift_scale'] * 100:.0f}%", pct(x["do_nothing"]), pct(x["retry_all"]), pct(x["retry_all_no_penalty"]))
            + f" {pct(x['backstop']):<9} | {pct(x['ceiling']):<9} |"
            for x in sensitivity
        ),
        "*  The main run assumes a rule-breaking retry works 40% as often as doing nothing. This column removes that.",
        "** Any action that would have worked for that case, ignoring every rule. No planner can beat it.",
        "",
        "READING THE RESULT",
        f"1. Backstop gets {(bs.treatment_recovery_rate - organic) / (ceiling - organic) * 100:.0f}% of the gain that was possible over doing nothing.",
        f"2. The holdout has only {bs.control_cases} cases and recovered less ({pct(bs.control_recovery_rate)}) than the treated cases would have",
        f"   untouched ({pct(organic)}), so the holdout lift is optimistic. The same-case lift is the fairer number.",
        f"3. Backstop sent {bs.total_contacts_sent:,} messages against {ra.total_contacts_sent:,}, {(1 - bs.total_contacts_sent / max(1, ra.total_contacts_sent)) * 100:.1f}% fewer.",
        "4. If the actions had no real uplift, Backstop would only match doing nothing. A live A/B test has to settle that.",
    ]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    import sys
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    benchmark = run_full_benchmark(1000, 20260901)
    report_text = generate_report_text(benchmark, run_sensitivity(generate(1000, 20260901), benchmark["backstop"]))
    try:
        print(report_text)
    except UnicodeEncodeError:
        print(report_text.replace("₹", "Rs. "))

    evidence_dir = Path("docs/evidence")
    evidence_dir.mkdir(parents=True, exist_ok=True)
    with open(evidence_dir / "eval_run.txt", "w", encoding="utf-8") as f:
        f.write(report_text)
    print("\nWrote evidence artifact to docs/evidence/eval_run.txt")
