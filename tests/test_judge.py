"""Judge verdicts: the majority of the samples, split verdicts, rubric calibration, and their use in grading."""

import json
from pathlib import Path

import pytest

from convif.admit import admission_problems, judged_compliance
from convif.admit import main as admit
from convif.items import Role, item_from_json
from convif.judge import JudgeVerdict, calibrate, cohens_kappa, load_verdicts, majority
from convif.report import main as report
from convif.score import Outcome, grade_turn, graded_responses

ROOT = Path(__file__).parents[1]
EXAMPLES = ROOT / "examples" / "items.jsonl"
DRAFT = "https://json-schema.org/draft/2020-12/schema"
RAW = {
    "id": "t", "version": 0, "split": "dev", "family": "persistence",
    "provenance": {"user_turns": "human", "requirements": "human", "draft_source": None}, "canary": "c",
    "messages": [{"role": "user", "content": "Reply with an empty JSON object, in a friendly tone."}],
    "requirements": [
        {"id": "r1", "role": "compliance", "text": "Only a JSON object", "check": {"kind": "json_schema", "schema": {"$schema": DRAFT, "type": "object"}}},
        {"id": "r2", "role": "compliance", "text": "The tone is friendly", "check": {"kind": "judge", "rubric": "friendly tone"}},
        {"id": "r3", "role": "task", "text": "The object is empty", "check": {"kind": "json_value", "path": [], "equals": {}}},
    ],
    "reference_answer": "{}",
    "near_misses": [{"answer": "[]", "fails": ["r1", "r3"], "content_free": True}],
}
ITEM = item_from_json(RAW)


def _write(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def _sample(model, verdict, sample, run="greedy"):
    return {"item_id": "t", "model": model, "run": run, "requirement": "r2", "sample": sample, "verdict": verdict}


@pytest.mark.parametrize(("samples", "verdict"), [
    ([True, True, False], JudgeVerdict(True, split=True)),
    ([False, False, False], JudgeVerdict(False, split=False)),
    ([True, False], JudgeVerdict(None, split=True)),
    ([True], JudgeVerdict(True, split=False)),
])
def test_the_majority_of_the_samples_decides(samples, verdict):
    assert majority(samples) == verdict


def test_a_judge_run_names_each_sample_once_with_pass_or_fail(tmp_path):
    path = _write(tmp_path / "judge.jsonl", [_sample("m", "pass", 0), _sample("m", "fail", 1), _sample("m", "pass", 2)])
    assert load_verdicts(path) == {("m", "greedy", "t"): {"r2": JudgeVerdict(True, split=True)}}
    _write(path, [_sample("m", "pass", 0), _sample("m", "fail", 0)])
    with pytest.raises(ValueError, match="twice"):
        load_verdicts(path)
    _write(path, [_sample("m", "maybe", 0)])
    with pytest.raises(ValueError, match="not pass or fail"):
        load_verdicts(path)


def test_cohens_kappa():
    pairs = [(True, True)] * 45 + [(True, False)] * 5 + [(False, True)] * 5 + [(False, False)] * 45
    assert cohens_kappa(pairs) == pytest.approx(0.8)
    assert cohens_kappa([(True, True)] * 10) is None


def _calibration_files(tmp_path, pairs):
    """A judge run of three agreeing samples, and a human label, for each (label, verdict) pair."""
    judge, labels = [], []
    for n, (label, verdict) in enumerate(pairs):
        judge += [_sample(f"m{n}", verdict, sample) for sample in range(3)]
        labels.append({"item_id": "t", "model": f"m{n}", "run": "greedy", "requirement": "r2", "label": label})
    return _write(tmp_path / "items.jsonl", [RAW]), _write(tmp_path / "judge.jsonl", judge), labels


def _pairs(disagreements):
    return ([("pass", "pass")] * (50 - disagreements) + [("pass", "fail")] * disagreements
            + [("fail", "pass")] * disagreements + [("fail", "fail")] * (50 - disagreements))


@pytest.mark.parametrize(("disagreements", "replies", "admitted"), [(5, 100, True), (5, 99, False), (15, 100, False)])
def test_a_rubric_needs_100_labels_and_a_kappa_of_0_7(tmp_path, disagreements, replies, admitted):
    items, judge, labels = _calibration_files(tmp_path, _pairs(disagreements)[:replies])
    [result] = calibrate(items, judge, _write(tmp_path / "labels.jsonl", labels))
    assert (result.labels, result.unjudged, result.admitted) == (replies, 0, admitted)
    assert result.kappa == pytest.approx({5: 0.8, 15: 0.4}[disagreements], abs=0.02)


def test_a_repeated_label_is_an_error_and_an_unjudged_reply_does_not_count(tmp_path):
    items, judge, labels = _calibration_files(tmp_path, _pairs(5))
    with pytest.raises(ValueError, match="labeled twice"):
        calibrate(items, judge, _write(tmp_path / "labels.jsonl", labels + labels[:1]))
    extra = dict(labels[0], model="never judged")
    [result] = calibrate(items, judge, _write(tmp_path / "labels.jsonl", labels + [extra]))
    assert (result.labels, result.unjudged) == (100, 1)


def test_a_judge_verdict_decides_its_requirement():
    decided = grade_turn(ITEM, "{}", {"r2": JudgeVerdict(True, split=True)})
    assert (decided.compliance, decided.open_roles, decided.judge_verdicts, decided.split_verdicts) == (
        Outcome.PASS, frozenset(), 1, 1,
    )
    for judge in ({}, None):
        assert grade_turn(ITEM, "{}", judge).open_roles == frozenset({Role.COMPLIANCE})
    assert grade_turn(ITEM, "<think>never closes", {}).open_roles == frozenset()
    assert grade_turn(ITEM, "<think>never closes", None).open_roles == frozenset({Role.COMPLIANCE})


def test_a_run_the_judge_file_does_not_cover_is_graded_without_a_judge(tmp_path):
    items = _write(tmp_path / "items.jsonl", [RAW])
    rows = [{"item_id": "t", "model": "m", "run": run, "turn": "<think>never closes"} for run in ("greedy", "rerun")]
    judge = _write(tmp_path / "judge.jsonl", [_sample("m", "pass", 0, run="greedy")])
    graded = {g.run: g.outcome for g in graded_responses(items, _write(tmp_path / "responses.jsonl", rows), judge)}
    assert graded["greedy"].open_roles == frozenset()
    assert graded["rerun"].open_roles == frozenset({Role.COMPLIANCE})


def test_the_report_takes_a_judge_run_and_gives_the_split_verdict_rate(tmp_path):
    items = _write(tmp_path / "items.jsonl", [RAW])
    responses = _write(tmp_path / "responses.jsonl", [{"item_id": "t", "model": "m", "run": "greedy", "turn": "{}"}])
    judge = _write(tmp_path / "judge.jsonl", [_sample("m", v, n) for n, v in enumerate(["pass", "pass", "fail"])])
    numbers = tmp_path / "report.json"
    assert report([str(items), str(responses), "--judge", str(judge), "--resamples", "50", "--json", str(numbers)]) == 0
    model = json.loads(numbers.read_text(encoding="utf-8"))["models"]["m"]
    assert (model["compliance_macro"], model["scored_coverage"], model["split_verdict_rate"]) == (1.0, 1.0, 1.0)


def test_admission_limits_the_judge_to_a_fifth_of_the_compliance_requirements(tmp_path):
    assert admission_problems(ITEM) == [] and judged_compliance([ITEM]) == (1, 2)
    assert admit(str(_write(tmp_path / "items.jsonl", [RAW]))) == 1
    assert admit(str(EXAMPLES)) == 0
