from backstop.diagnose.taxonomy import HARD_STOP, NEVER_RETRY, REASON_MAP
from backstop.eval.simulator import SimulationMetrics, simulate_case_outcome
from backstop.models import Action, RootCause


def run_do_nothing(cases: list[dict]) -> SimulationMetrics:
    """Baseline 1: Do-Nothing (Pure organic recovery control)."""
    metrics = SimulationMetrics(strategy_name="Do nothing")
    for raw in cases:
        metrics.total_cases += 1
        is_control = raw.get("cohort_arm") == "control"
        if is_control:
            metrics.control_cases += 1
        else:
            metrics.treatment_cases += 1

        reason = raw.get("error_reason", "")
        root_cause = REASON_MAP.get(reason, RootCause.UNKNOWN)
        recovered, paise, rec_time, contacts = simulate_case_outcome(
            raw, Action.NO_ACTION, root_cause, is_policy_compliant=True, policy_violations_count=0
        )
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


def run_retry_all_3x(cases: list[dict], **assumptions: float) -> SimulationMetrics:
    """Baseline 2: Blindly retry all failed payments 3x immediately with customer SMS."""
    metrics = SimulationMetrics(strategy_name="Retry-all ×3")
    for raw in cases:
        metrics.total_cases += 1
        is_control = raw.get("cohort_arm") == "control"
        if is_control:
            metrics.control_cases += 1
        else:
            metrics.treatment_cases += 1

        reason = raw.get("error_reason", "")
        root_cause = REASON_MAP.get(reason, RootCause.UNKNOWN)

        # Blindly retries even terminal instruments, risk declines, outside quiet hours, without pre-debit notice.
        # The holdout is left alone, exactly as in the Backstop run.
        violations = 0
        if root_cause in HARD_STOP and not is_control:
            metrics.hard_stops_auto_actioned += 1
            violations += 1
        if root_cause in NEVER_RETRY:
            violations += 1
        if raw.get("is_recurring"):
            violations += 1  # No 24h pre-debit notice, ignores AFA
        if raw.get("error_source") == "business":
            violations += 1  # Blames customer for merchant defect

        # 3 retry attempts + 2 SMS notifications
        if not is_control:
            metrics.total_contacts_sent += 2
            metrics.policy_violations += violations

        recovered, paise, rec_time, _ = simulate_case_outcome(
            raw,
            Action.RETRY_SAME_RAIL,
            root_cause,
            is_policy_compliant=(violations == 0),
            policy_violations_count=violations,
            **assumptions,
        )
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


def run_ceiling(cases: list[dict], **assumptions: float) -> SimulationMetrics:
    """Upper bound: for each treated case, any action that would have worked, ignoring every rule."""
    metrics = SimulationMetrics(strategy_name="Ceiling")
    for raw in cases:
        metrics.total_cases += 1
        if raw.get("cohort_arm") == "control":
            metrics.control_cases += 1
            continue
        metrics.treatment_cases += 1
        root_cause = REASON_MAP.get(raw.get("error_reason", ""), RootCause.UNKNOWN)
        if any(simulate_case_outcome(raw, a, root_cause, True, **assumptions)[0] for a in Action):
            metrics.treatment_recovered_count += 1
    return metrics
