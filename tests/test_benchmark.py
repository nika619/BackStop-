"""The published benchmark must compare every strategy on the same terms."""
import pytest

from backstop.eval.generator import generate
from backstop.eval.report import generate_report_text, run_full_benchmark, run_sensitivity


@pytest.fixture(scope="module")
def benchmark():
    with pytest.MonkeyPatch.context() as mp:
        mp.delenv("GEMINI_API_KEY", raising=False)
        yield run_full_benchmark()


def test_only_treated_cases_are_messaged(benchmark):
    assert benchmark["retry_all"].total_contacts_sent == 2 * benchmark["retry_all"].treatment_cases


def test_every_strategy_leaves_the_same_holdout_alone(benchmark):
    recovered = {benchmark[k].control_recovered_count for k in ("do_nothing", "retry_all", "backstop")}
    assert len(recovered) == 1


def test_sensitivity_brackets_the_result(benchmark):
    rows = run_sensitivity(generate(), benchmark["backstop"])
    assert rows[0]["backstop"] == benchmark["backstop"].treatment_recovery_rate
    assert rows[-1]["backstop"] == rows[-1]["do_nothing"]  # no assumed uplift, no gain
    assert all(r["backstop"] <= r["ceiling"] for r in rows)


def test_committed_evidence_matches_the_code(benchmark):
    with open("docs/evidence/eval_run.txt", encoding="utf-8") as f:
        assert f.read() == generate_report_text(benchmark, run_sensitivity(generate(), benchmark["backstop"]))
