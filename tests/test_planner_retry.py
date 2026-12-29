"""What the planner does when Gemini answers badly or not at all."""
from datetime import datetime, timezone

import pytest

from backstop.models import Action, Case, PaymentEvent, RootCause
from backstop.planner import planner

PERMITTED = frozenset({Action.RETRY_SAME_RAIL, Action.NO_ACTION})
GOOD = '{"action": "retry_same_rail"}'


def run_plan(monkeypatch, replies):
    calls = []

    def fake_gemini(system_instruction, user_content):
        calls.append(user_content)
        reply = replies[len(calls) - 1]
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(planner, "GEMINI_CIRCUIT_BROKEN_UNTIL", 0.0)
    monkeypatch.setattr(planner, "call_gemini", fake_gemini)
    event = PaymentEvent(event_id="e1", payment_id="p1", customer_ref="c1", amount_paise=99900,
                         failed_at=datetime.now(timezone.utc))
    case = Case(payment_event_id="e1", payment_id="p1", customer_ref="c1", root_cause=RootCause.TRANSIENT_INFRA)
    action, details = planner.plan(case, event, PERMITTED)
    return action, details, len(calls)


def test_invalid_output_is_retried_once(monkeypatch):
    action, _, calls = run_plan(monkeypatch, ["not json", GOOD])
    assert (action, calls) == (Action.RETRY_SAME_RAIL, 2)


@pytest.mark.parametrize("bad", ["not json", "[]", None, '{"action": "issue_refund"}', '{"action": "escalate_human"}'])
def test_two_invalid_outputs_take_the_safest_action(monkeypatch, bad):
    action, _, calls = run_plan(monkeypatch, [bad, bad])
    assert (action, calls) == (Action.NO_ACTION, 2)


def test_quota_error_is_not_retried(monkeypatch):
    action, details, calls = run_plan(monkeypatch, [RuntimeError("429 RESOURCE_EXHAUSTED")])
    assert (action, calls) == (Action.RETRY_SAME_RAIL, 1)
    assert details["mode"] == "deterministic_heuristic"
    assert planner.GEMINI_CIRCUIT_BROKEN_UNTIL > 0
