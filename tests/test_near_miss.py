"""Near-miss operators on small inputs, and covering sets that admit the format examples."""

import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from convif.admit import admission_problems
from convif.items import NearMiss, Role, item_from_json, load_items
from convif.near_miss import (
    covering_set,
    empty_text,
    json_add_key,
    json_blank_values,
    json_change_case,
    json_change_type,
    json_drop_key,
    json_empty,
    json_nest_deeper,
    json_reorder_array,
    jsonl_add_key,
    jsonl_blank_values,
    jsonl_drop_line,
    jsonl_duplicate_line,
    jsonl_merge_lines,
    main,
    propose,
    table_add_blank_line,
    table_blank_values,
    table_drop_header,
    table_header_only,
    table_swap_columns,
    table_trim_decimals,
    table_unquote_delimiter,
    table_unquote_embedded_quotes,
    text_code_fence,
    text_preamble,
    text_strip,
    text_trailing_note,
    tsv_literal_tabs,
    tsv_tabs_to_spaces,
)

ROOT = Path(__file__).parents[1]
EXAMPLES = ROOT / "examples" / "items.jsonl"
EXAMPLE_ITEMS = load_items(EXAMPLES)

CASES = {
    "json-drop-key": (json_drop_key, '{"a": 1, "b": {"c": 2}}', ['{"b": {"c": 2}}', '{"a": 1}', '{"a": 1, "b": {}}']),
    "json-drop-key-compact": (json_drop_key, '{"a":1,"b":2}', ['{"b":2}', '{"a":1}']),
    "json-drop-key-outer-space": (json_drop_key, ' {"a": 1}\n', [' {}\n']),
    "json-add-key": (json_add_key, '{"a": [{"b": 1}]}', ['{"a": [{"b": 1}], "extra": "added"}', '{"a": [{"b": 1, "extra": "added"}]}']),
    "json-add-key-indented": (json_add_key, '{\n  "a": 1\n}', ['{\n  "a": 1,\n  "extra": "added"\n}']),
    "json-change-type": (json_change_type, '{"a": 1, "b": "x", "c": [true]}', [
        '{"a": "1", "b": "x", "c": [true]}', '{"a": 1, "b": ["x"], "c": [true]}',
        '{"a": 1, "b": "x", "c": "[true]"}', '{"a": 1, "b": "x", "c": ["true"]}']),
    "json-reorder-array": (json_reorder_array, '{"a": [1, 2, 3], "b": [4, 4]}', ['{"a": [3, 1, 2], "b": [4, 4]}']),
    "json-change-case": (json_change_case, '{"a": "Mixed", "b": "UP", "c": "2026-10-24"}', [
        '{"a": "MIXED", "b": "UP", "c": "2026-10-24"}', '{"a": "Mixed", "b": "up", "c": "2026-10-24"}']),
    "json-change-case-non-ascii": (json_change_case, '{"a": "Café"}', ['{"a": "CAFÉ"}']),
    "json-nest-deeper": (json_nest_deeper, "[1, 2]", ['{"data": [1, 2]}']),
    "json-empty-object": (json_empty, '{"a": 1}', ["{}"]),
    "json-empty-array": (json_empty, "[1]", ["[]"]),
    "json-blank-values": (json_blank_values, '{"a": "x", "b": [1, true, null]}', ['{"a": "", "b": [0, false, null]}']),
    "jsonl-drop-line": (jsonl_drop_line, '{"a": 1}\n{"a": 2}', ['{"a": 2}', '{"a": 1}']),
    "jsonl-duplicate-line": (jsonl_duplicate_line, '{"a": 1}\n{"a": 2}', ['{"a": 1}\n{"a": 1}\n{"a": 2}', '{"a": 1}\n{"a": 2}\n{"a": 2}']),
    "jsonl-add-key": (jsonl_add_key, '{"a": 1}\n{"a": 2}', ['{"a": 1, "extra": "added"}\n{"a": 2}', '{"a": 1}\n{"a": 2, "extra": "added"}']),
    "jsonl-merge-lines": (jsonl_merge_lines, '{"a": 1}\n{"a": 2}', ['{"a": 1} {"a": 2}']),
    "jsonl-blank-values": (jsonl_blank_values, '{"a": "x"}\n{"a": "y"}', ['{"a": ""}\n{"a": ""}']),
    "csv-unquote-delimiter": (table_unquote_delimiter, 'k,v\n"x, y",1', ["k,v\nx, y,1"]),
    "csv-unquote-embedded-quotes": (table_unquote_embedded_quotes, 'k,v\n"say ""hi""",1', ['k,v\nsay ""hi"",1']),
    "csv-trim-decimals": (table_trim_decimals, "k,v\na,3.00\nb,4.50\nc,5.25\nd,100", [
        "k,v\na,3\nb,4.50\nc,5.25\nd,100", "k,v\na,3.00\nb,4.5\nc,5.25\nd,100"]),
    "csv-drop-header": (table_drop_header, "k,v\na,1", ["a,1"]),
    "csv-drop-header-crlf": (table_drop_header, "k,v\r\na,1\r\nb,2", ["a,1\r\nb,2"]),
    "csv-swap-columns": (table_swap_columns, "k,v,w\na,1,x", ["v,k,w\n1,a,x", "k,w,v\na,x,1"]),
    "csv-add-blank-line": (table_add_blank_line, "k,v\na,1", ["k,v\n\na,1"]),
    "tsv-tabs-to-spaces": (tsv_tabs_to_spaces, "k\tv\na\t1", ["k    v\na    1"]),
    "tsv-literal-tabs": (tsv_literal_tabs, "k\tv\na\t1", ["k\\tv\na\\t1"]),
    "table-header-only": (table_header_only, "k,v\na,1", ["k,v"]),
    "table-blank-values": (table_blank_values, "k,v\na,1\nb,2", ["k,v\n,\n,"]),
    "text-code-fence": (text_code_fence, "x", ["```\nx\n```"]),
    "text-preamble": (text_preamble, "x", ["Here is the result:\nx"]),
    "text-trailing-note": (text_trailing_note, "x", ["x\n\nLet me know if you need any changes."]),
    "text-strip": (text_strip, " x\n", ["x"]),
    "empty-text": (empty_text, "x", [""]),
}

JSON_OPERATORS = [json_drop_key, json_add_key, json_change_type, json_reorder_array, json_change_case, json_nest_deeper,
                  json_empty, json_blank_values]
JSONL_OPERATORS = [jsonl_drop_line, jsonl_duplicate_line, jsonl_add_key, jsonl_merge_lines, jsonl_blank_values]
TABLE_OPERATORS = [table_unquote_delimiter, table_unquote_embedded_quotes, table_trim_decimals, table_drop_header,
                   table_swap_columns, table_add_blank_line, tsv_tabs_to_spaces, tsv_literal_tabs, table_header_only,
                   table_blank_values]

NOT_APPLICABLE = {
    "json-on-csv": (JSON_OPERATORS, "k,v\na,1"),
    "json-on-a-string": (JSON_OPERATORS, '"k,v"'),
    "jsonl-on-csv": (JSONL_OPERATORS, "k,v\na,1"),
    "jsonl-on-indented-json": (JSONL_OPERATORS, '{\n  "a": 1\n}'),
    "table-on-jsonl": (TABLE_OPERATORS, '{"a": 1, "b": 2}\n{"a": 3, "b": 4}'),
    "table-on-prose-with-commas": (TABLE_OPERATORS, "Yes, I agree.\nNo, I do not."),
    "table-on-one-row": (TABLE_OPERATORS, "k,v"),
    "tsv-on-csv": ([tsv_tabs_to_spaces, tsv_literal_tabs], "k,v\na,1"),
    "unquote-on-tsv-quotes": ([table_unquote_delimiter, table_unquote_embedded_quotes], 'k\tv\n"x"\t1'),
    "strip-without-outer-space": ([text_strip], "x"),
    "case-without-letters": ([json_change_case], '{"a": "2026-10-24"}'),
}


@pytest.mark.parametrize(("operator", "reference", "answers"), CASES.values(), ids=CASES.keys())
def test_operator_makes_what_it_claims(operator, reference, answers):
    assert operator(reference) == [(operator.__name__, answer) for answer in answers]


@pytest.mark.parametrize(("operators", "reference"), NOT_APPLICABLE.values(), ids=NOT_APPLICABLE.keys())
def test_operator_returns_nothing_when_its_format_does_not_parse(operators, reference):
    assert [operator(reference) for operator in operators] == [[] for _ in operators]


def _code_checked(item):
    return {r.id for r in item.requirements if r.check["kind"] != "judge"}


@pytest.mark.parametrize("item", EXAMPLE_ITEMS, ids=[item.id for item in EXAMPLE_ITEMS])
def test_covering_set_admits_each_example(item):
    cover = covering_set(item, propose(item))
    compliance = {r.id for r in item.requirements if r.role is Role.COMPLIANCE}
    assert _code_checked(item) <= {rid for c in cover for rid in c.fails}
    assert any(c.content_free and compliance & set(c.fails) for c in cover)
    assert len(cover) <= len(_code_checked(item)) + 1
    proposed = replace(item, near_misses=tuple(NearMiss(c.answer, c.fails, c.content_free) for c in cover))
    assert admission_problems(proposed) == []


@pytest.mark.parametrize(
    ("item_id", "operator"), [("repair-example-1", "scripted_answer"), ("persist-example-1", "scripted_answer_1")]
)
def test_covering_set_starts_with_the_scripted_answer_unchanged(item_id, operator):
    item = next(item for item in EXAMPLE_ITEMS if item.id == item_id)
    first = covering_set(item, propose(item))[0]
    assert (first.operator, first.answer) == (operator, item.messages[1]["content"])
    assert any(r.role is Role.TASK and r.id in first.fails for r in item.requirements)


def _raw_item(requirements, reference):
    return {
        "id": "t", "version": 0, "split": "example", "family": "exact_output",
        "provenance": {"user_turns": "human", "requirements": "human", "draft_source": None}, "canary": "c",
        "messages": [{"role": "user", "content": "Reply with the JSON object {\"a\": 1}."}],
        "requirements": requirements, "reference_answer": reference, "near_misses": [],
    }


def test_propose_keeps_answers_that_fail_a_code_check_and_marks_content_free_ones():
    item = item_from_json(_raw_item([
        {"id": "r1", "role": "compliance", "text": "A JSON object; a code fence is fine",
         "check": {"kind": "json_schema", "schema": {"$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object"}, "fence": "allow"}},
        {"id": "r2", "role": "task", "text": "a is 1", "check": {"kind": "json_value", "path": ["a"], "equals": 1, "fence": "allow"}},
        {"id": "r3", "role": "compliance", "text": "A friendly tone", "check": {"kind": "judge", "rubric": "friendly tone"}},
    ], '{"a": 1}'))
    candidates = propose(item)
    answers = [c.answer for c in candidates]
    assert '```\n{"a": 1}\n```' not in answers
    assert '{"a": 1, "extra": "added"}' not in answers
    assert '{"a": "1"}' in answers
    assert all(c.fails and "r3" not in c.fails for c in candidates)
    assert [c.answer for c in candidates if c.content_free] == ['{"a": 0}', "{}", ""]


def test_cli_lines_pasted_into_the_examples_admit_them_and_the_file_is_unchanged(tmp_path, capsys):
    path = tmp_path / "items.jsonl"
    path.write_bytes(EXAMPLES.read_bytes())
    assert main([str(path)]) == 0
    assert path.read_bytes() == EXAMPLES.read_bytes()
    lines = capsys.readouterr().out.splitlines()
    assert [line for line in lines if line.startswith("#")] == [f"# {item.id}" for item in EXAMPLE_ITEMS]
    pasted = {}
    for line in lines:
        if line.startswith("#"):
            current = pasted.setdefault(line[2:], [])
        else:
            current.append(json.loads(line))
    for raw in map(json.loads, EXAMPLES.read_text(encoding="utf-8").splitlines()):
        assert all(list(m) == ["answer", "fails", "content_free", "operator"] for m in pasted[raw["id"]])
        assert admission_problems(item_from_json(dict(raw, near_misses=pasted[raw["id"]]))) == []


def test_cli_reports_requirements_and_content_free_gaps(tmp_path, capsys):
    path = tmp_path / "items.jsonl"
    path.write_text(json.dumps(_raw_item([
        {"id": "r1", "role": "compliance", "text": "Never says forbidden", "check": {"kind": "absent", "texts": ["forbidden"]}},
        {"id": "r2", "role": "task", "text": "Says hello", "check": {"kind": "contains_exact", "text": "hello"}},
    ], "hello world")) + "\n", encoding="utf-8")
    assert main([str(path), "--item", "t"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "# t",
        '{"answer": "", "fails": ["r2"], "content_free": true, "operator": "empty_text"}',
        "# no candidate targets r1",
        "# no content-free candidate fails a compliance requirement",
    ]
    with pytest.raises(SystemExit):
        main([str(path), "--item", "missing"])


def test_cli_output_is_the_same_under_different_hash_seeds():
    outputs = []
    for seed in ("0", "1", "2"):
        env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONIOENCODING="utf-8", PYTHONPATH=str(ROOT))
        result = subprocess.run([sys.executable, "-m", "convif.near_miss", str(EXAMPLES)], cwd=ROOT, env=env,
                                capture_output=True, encoding="utf-8", check=True)
        outputs.append(result.stdout)
    assert outputs[0].count("\n") > 3
    assert outputs[1] == outputs[0] and outputs[2] == outputs[0]
