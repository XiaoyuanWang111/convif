"""Judge calibration: picking replies to label, the blinded sheet, and comparing the labels with the judge."""

import csv

import pytest

from convif.calibration import CalibrationKey, cohens_kappa, compare, export, main
from convif.label import read_labels
from convif.records import text_sha256
from support import judged_item, write_jsonl


def _pairs(disagreements):
    return ([("pass", "pass")] * (50 - disagreements) + [("pass", "fail")] * disagreements
            + [("fail", "pass")] * disagreements + [("fail", "fail")] * (50 - disagreements))


def _setup(tmp_path, pairs, turn="{}"):
    """One item, and for each (label, verdict) pair a model whose reply three agreeing judge samples got."""
    items = write_jsonl(tmp_path / "items.jsonl", [judged_item("t")])
    responses = write_jsonl(tmp_path / "responses.jsonl", [
        {"item_id": "t", "model": f"m{n}", "run": "greedy", "turn": turn} for n in range(len(pairs))
    ])
    judge = write_jsonl(tmp_path / "judge.jsonl", [
        {"item_id": "t", "model": f"m{n}", "run": "greedy", "requirement": "r2", "sample": s, "verdict": verdict,
         "judge": "j", "reply_sha256": text_sha256(turn)}
        for n, (_, verdict) in enumerate(pairs) for s in range(3)
    ])
    return items, responses, judge


def _fill(out, labels_by_model):
    """Fill labels.csv the way a labeler would, from the key's case-to-model map."""
    key = CalibrationKey.read(out / "key.json")
    rows = read_labels(out / "labels.csv")
    for row in rows:
        row["label"] = labels_by_model.get(key.cases[row["case"]].model, "")
    with open(out / "labels.csv", "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return key


def test_cohens_kappa():
    pairs = [(True, True)] * 45 + [(True, False)] * 5 + [(False, True)] * 5 + [(False, False)] * 45
    assert cohens_kappa(pairs) == pytest.approx(0.8)
    assert cohens_kappa([(True, True)] * 10) is None


@pytest.mark.parametrize(("disagreements", "replies", "admitted"), [(5, 100, True), (5, 99, False), (15, 100, False)])
def test_a_rubric_needs_100_labels_and_a_kappa_of_0_7(tmp_path, disagreements, replies, admitted):
    pairs = _pairs(disagreements)[:replies]
    items, responses, judge = _setup(tmp_path, pairs)
    out = tmp_path / "labels"
    export(items, responses, out, "greedy", 200, seed=1)
    key = _fill(out, {f"m{n}": label for n, (label, _) in enumerate(pairs)})
    [result] = compare(items, judge, key, read_labels(out / "labels.csv"))
    assert (result.labels, result.unjudged, result.ambiguous, result.unlabeled, result.admitted) == (replies, 0, 0, 0, admitted)
    assert result.kappa == pytest.approx({5: 0.8, 15: 0.4}[disagreements], abs=0.02)


def test_the_sheet_hides_the_model_and_the_export_spreads_cases_across_models(tmp_path):
    items = write_jsonl(tmp_path / "items.jsonl", [judged_item(f"t{i}") for i in range(5)] + [judged_item("u", rubric="polite")])
    rows = [{"item_id": f"t{i}", "model": model, "run": run, "turn": "{}"}
            for i in range(5) for model in ("alpha-model", "beta-model") for run in ("greedy", "rerun")]
    rows.append({"item_id": "u", "model": "alpha-model", "run": "greedy", "turn": "<think>never closes"})
    responses = write_jsonl(tmp_path / "responses.jsonl", rows)
    key = export(items, responses, tmp_path / "labels", "greedy", 4, seed=7)
    models = [case.model for case in key.cases.values()]
    assert sorted(models) == ["alpha-model"] * 2 + ["beta-model"] * 2
    assert {case.run for case in key.cases.values()} == {"greedy"}
    text = (tmp_path / "labels" / "sheet.txt").read_text(encoding="utf-8")
    assert "alpha-model" not in text and "beta-model" not in text
    assert text.count("=== CASE ") == 4 and "RUBRIC\nfriendly tone" in text and "⟪BEGIN REPLY⟫\n{}\n⟪END REPLY⟫" in text
    assert [row["case"] for row in read_labels(tmp_path / "labels" / "labels.csv")] == list(key.cases)
    assert export(items, responses, tmp_path / "again", "greedy", 4, seed=7).cases == key.cases
    with pytest.raises(FileExistsError):
        export(items, responses, tmp_path / "labels", "greedy", 4, seed=7)


def test_ambiguous_empty_and_unjudged_labels_are_counted_apart(tmp_path):
    pairs = _pairs(5)
    items, responses, judge = _setup(tmp_path, pairs)
    write_jsonl(responses, [{"item_id": "t", "model": f"m{n}", "run": "greedy", "turn": "{}"} for n in range(len(pairs) + 1)])
    out = tmp_path / "labels"
    export(items, responses, out, "greedy", 200, seed=1)
    labels = {f"m{n}": label for n, (label, _) in enumerate(pairs)} | {"m0": "ambiguous", "m1": "", f"m{len(pairs)}": "pass"}
    key = _fill(out, labels)
    [result] = compare(items, judge, key, read_labels(out / "labels.csv"))
    assert (result.labels, result.unjudged, result.ambiguous, result.unlabeled) == (98, 1, 1, 1)


def test_a_changed_item_another_reply_or_a_repeated_label_is_an_error(tmp_path):
    pairs = _pairs(5)
    items, responses, judge = _setup(tmp_path, pairs)
    out = tmp_path / "labels"
    export(items, responses, out, "greedy", 200, seed=1)
    key = _fill(out, {f"m{n}": label for n, (label, _) in enumerate(pairs)})
    rows = read_labels(out / "labels.csv")
    with pytest.raises(ValueError, match="labeled twice"):
        compare(items, judge, key, rows + rows[:1])
    with pytest.raises(ValueError, match="is not one of"):
        compare(items, judge, key, [dict(rows[0], label="yes")])
    _setup(tmp_path, pairs, turn="{ }")
    with pytest.raises(ValueError, match="judged another reply"):
        compare(items, judge, key, rows)
    write_jsonl(items, [judged_item("t", rubric="warm tone")])
    with pytest.raises(ValueError, match="changed after the export"):
        compare(items, judge, key, rows)


def test_command_line(tmp_path):
    pairs = _pairs(5)
    items, responses, judge = _setup(tmp_path, pairs)
    out = tmp_path / "labels"
    assert main(["export", str(items), str(responses), str(out), "--per-rubric", "150", "--seed", "3"]) == 0
    _fill(out, {f"m{n}": label for n, (label, _) in enumerate(pairs)})
    assert main(["compare", str(items), str(judge), str(out / "key.json"), str(out / "labels.csv")]) == 0
