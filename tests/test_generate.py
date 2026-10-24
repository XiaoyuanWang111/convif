"""The generation runner and its client: request settings per run, responses, failures, and resuming."""

import json
from pathlib import Path

import pytest

from convif.client import Endpoint, EndpointError
from convif.generate import SEED, GenerationCounts, generate, main, run_settings
from convif.items import load_items
from convif.records import read_jsonl
from convif.score import graded_responses

ROOT = Path(__file__).parents[1]
EXAMPLES = ROOT / "examples" / "items.jsonl"
ITEMS = [json.loads(line) for line in EXAMPLES.read_text(encoding="utf-8").splitlines()]


def _generate(endpoint, out, *extra):
    return main([str(EXAMPLES), str(out), "--base-url", endpoint.url, "--model", "m", "--max-tokens", "64", *extra])


def test_the_run_name_sets_the_sampling():
    greedy = run_settings("greedy", "m", 64, None, None, None)
    assert (greedy.temperature, greedy.seed, greedy.system_sha256) == (0.0, SEED, None)
    sampled = run_settings("sample3", "m", 64, "Be brief.", {"enable_thinking": False}, None)
    assert (sampled.temperature, sampled.seed, sampled.template_kwargs) == (0.7, SEED + 3, {"enable_thinking": False})
    assert sampled.system_sha256 is not None
    with pytest.raises(ValueError, match="sample0"):
        run_settings("sample_1", "m", 64, None, None, None)



def test_an_as_sent_run_leaves_the_sampling_to_the_server(endpoint, tmp_path):
    as_sent = run_settings("as_sent1", "m", 64, None, None, None)
    assert (as_sent.temperature, as_sent.seed) == (None, None)
    with pytest.raises(ValueError, match="as_sent0"):
        run_settings("as_sent", "m", 64, None, None, None)
    out = tmp_path / "responses.jsonl"
    assert _generate(endpoint, out, "--run", "as_sent0") == 0
    bodies = endpoint.bodies()
    assert len(bodies) == len(ITEMS) and all("temperature" not in b and "seed" not in b for b in bodies)
    settings = read_jsonl(tmp_path / "responses.manifest.jsonl")[0]["settings"]
    assert (settings["temperature"], settings["seed"]) == (None, None)

def test_a_run_sends_each_conversation_unchanged_and_writes_one_response_per_item(endpoint, tmp_path):
    endpoint.respond = lambda body: (200, endpoint.completion("reply to " + body["messages"][-1]["content"][:20]))
    out, kwargs = tmp_path / "responses.jsonl", ["--template-kwargs", '{"enable_thinking": false}']
    assert _generate(endpoint, out, "--run", "greedy", *kwargs) == 0
    bodies = endpoint.bodies()
    assert sorted(json.dumps(b["messages"]) for b in bodies) == sorted(json.dumps(i["messages"]) for i in ITEMS)
    assert {(b["temperature"], b["seed"], b["max_tokens"], json.dumps(b["chat_template_kwargs"])) for b in bodies} == {
        (0.0, SEED, 64, '{"enable_thinking": false}')
    }
    rows = read_jsonl(out)
    assert sorted(r["item_id"] for r in rows) == sorted(i["id"] for i in ITEMS)
    assert {(r["model"], r["run"], r["finish_reason"]) for r in rows} == {("m", "greedy", "stop")}
    assert all(r["turn"].startswith("reply to ") and r["usage"]["completion_tokens"] == 5 for r in rows)
    manifest = read_jsonl(tmp_path / "responses.manifest.jsonl")
    assert [m["event"] for m in manifest] == ["start", "finish"]
    assert (manifest[0]["served_models"], manifest[1]["written"]) == (["m", "judge-model"], len(ITEMS))
    assert _generate(endpoint, out, "--run", "greedy", *kwargs) == 0
    assert len(endpoint.bodies()) == len(ITEMS)
    assert read_jsonl(tmp_path / "responses.manifest.jsonl")[-1] | {"seconds": 0, "time": ""} == {
        "event": "finish", "model": "m", "run": "greedy", "written": 0, "skipped": len(ITEMS), "failed": 0, "seconds": 0,
        "time": "",
    }


def test_a_system_instruction_comes_first_and_the_api_key_stays_in_the_header(endpoint, tmp_path, monkeypatch):
    system = tmp_path / "system.txt"
    system.write_text("Answer carefully.", encoding="utf-8")
    monkeypatch.setenv("CONVIF_TEST_KEY", "test-key-123")
    out = tmp_path / "responses.jsonl"
    assert _generate(endpoint, out, "--run", "sample2", "--system-file", str(system), "--api-key-env", "CONVIF_TEST_KEY") == 0
    bodies = endpoint.bodies()
    assert all(b["messages"][0] == {"role": "system", "content": "Answer carefully."} for b in bodies)
    assert {(b["temperature"], b["seed"]) for b in bodies} == {(0.7, SEED + 2)}
    assert set(endpoint.authorizations) == {"Bearer test-key-123"}
    assert "test-key-123" not in (tmp_path / "responses.manifest.jsonl").read_text(encoding="utf-8")


def test_a_reasoning_effort_is_sent_as_the_request_field_and_recorded(endpoint, tmp_path):
    out = tmp_path / "responses.jsonl"
    assert _generate(endpoint, out, "--run", "greedy", "--reasoning-effort", "low") == 0
    assert _generate(endpoint, out, "--run", "rerun") == 0
    assert [b.get("reasoning_effort") for b in endpoint.bodies()] == ["low"] * len(ITEMS) + [None] * len(ITEMS)
    starts = [m for m in read_jsonl(tmp_path / "responses.manifest.jsonl") if m["event"] == "start"]
    assert [m["settings"]["reasoning_effort"] for m in starts] == ["low", None]


def test_extra_body_fields_are_sent_and_recorded_and_belong_to_the_run(endpoint, tmp_path):
    out, extra = tmp_path / "responses.jsonl", ["--extra-body", '{"skip_special_tokens": false}']
    assert _generate(endpoint, out, "--run", "greedy", *extra) == 0
    assert {b["skip_special_tokens"] for b in endpoint.bodies()} == {False}
    starts = [m for m in read_jsonl(tmp_path / "responses.manifest.jsonl") if m["event"] == "start"]
    assert starts[0]["settings"]["extra_body"] == {"skip_special_tokens": False}
    with pytest.raises(SystemExit):
        _generate(endpoint, out, "--run", "greedy")
    assert _generate(endpoint, out, "--run", "rerun") == 0
    assert "skip_special_tokens" not in endpoint.bodies()[-1]


def test_extra_body_may_not_replace_a_field_the_generator_sets(endpoint, tmp_path):
    with pytest.raises(SystemExit):
        _generate(endpoint, tmp_path / "responses.jsonl", "--run", "greedy", "--extra-body", '{"temperature": 1.0}')
    assert endpoint.bodies() == []


def test_a_run_started_before_a_setting_existed_takes_its_default(endpoint, tmp_path):
    out, manifest = tmp_path / "responses.jsonl", tmp_path / "responses.manifest.jsonl"
    assert _generate(endpoint, out, "--run", "greedy") == 0
    entries = read_jsonl(manifest)
    for entry in entries:
        entry.get("settings", {}).pop("extra_body", None)
    manifest.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8")
    rows = out.read_text(encoding="utf-8").splitlines(keepends=True)
    out.write_text("".join(rows[1:]), encoding="utf-8")
    assert _generate(endpoint, out, "--run", "greedy") == 0
    assert len(read_jsonl(out)) == len(ITEMS)
    with pytest.raises(SystemExit):
        _generate(endpoint, out, "--run", "greedy", "--extra-body", '{"skip_special_tokens": false}')


def test_an_endpoint_that_does_not_serve_the_model_stops_the_run_before_any_request(endpoint, tmp_path):
    out = tmp_path / "responses.jsonl"
    with pytest.raises(SystemExit):
        main([str(EXAMPLES), str(out), "--base-url", endpoint.url, "--model", "other", "--max-tokens", "64", "--run", "greedy"])
    assert endpoint.bodies() == [] and not out.exists()


def test_reasoning_without_final_content_is_a_null_turn_that_fails_every_requirement(endpoint, tmp_path):
    out = tmp_path / "responses.jsonl"
    endpoint.respond = lambda body: (200, endpoint.completion(None, reasoning="still thinking"))
    assert _generate(endpoint, out, "--run", "greedy", "--label", "reasoner") == 0
    endpoint.respond = lambda body: (200, endpoint.completion(None))
    assert _generate(endpoint, out, "--run", "greedy", "--label", "silent") == 0
    rows = read_jsonl(out)
    assert {(r["model"], r["turn"], r["reasoning"]) for r in rows} == {("reasoner", None, "still thinking"), ("silent", "", None)}
    outcomes = [(g.model, g.outcome.extraction_failure) for g in graded_responses(EXAMPLES, out)]
    assert sorted(set(outcomes)) == [("reasoner", True), ("silent", False)]


def test_a_failed_request_is_recorded_apart_and_a_second_invocation_fills_it_in(endpoint, tmp_path):
    def flaky(body):
        text = body["messages"][0]["content"]
        if "spreadsheet" in text:
            return 503, {"error": "overloaded"}
        if "tickets" in text:
            return 400, {"error": "bad request"}
        return 200, endpoint.completion("ok")

    endpoint.respond = flaky
    items, out = load_items(EXAMPLES), tmp_path / "responses.jsonl"
    settings = run_settings("greedy", "m", 64, None, None, None)
    client = Endpoint(endpoint.url, retries=2, backoff=0)
    assert generate(items, out, client, "m", "greedy", settings, None, 4) == GenerationCounts(len(items) - 2, 0, 2)
    attempts = [b["messages"][0]["content"] for b in endpoint.bodies()]
    assert sum("spreadsheet" in a for a in attempts) == 3 and sum("tickets" in a for a in attempts) == 1
    failures = {f["item_id"]: (f["model"], f["run"], f["reason"]) for f in read_jsonl(tmp_path / "responses.failures.jsonl")}
    assert failures == {"exact-example-1": ("m", "greedy", "endpoint"), "source-example-1": ("m", "greedy", "endpoint")}
    assert {r["item_id"] for r in read_jsonl(out)}.isdisjoint(failures)
    endpoint.respond = lambda body: (200, endpoint.completion("ok"))
    assert generate(items, out, client, "m", "greedy", settings, None, 4) == GenerationCounts(2, len(items) - 2, 0)
    assert sorted(r["item_id"] for r in read_jsonl(out)) == sorted(i["id"] for i in ITEMS)


def test_a_run_keeps_the_settings_it_started_with(endpoint, tmp_path):
    out = tmp_path / "responses.jsonl"
    assert _generate(endpoint, out, "--run", "greedy") == 0
    with pytest.raises(SystemExit):
        _generate(endpoint, out, "--run", "greedy", "--max-tokens", "128")
    assert _generate(endpoint, out, "--run", "rerun", "--max-tokens", "128") == 0


def test_a_completion_without_a_message_is_an_endpoint_error(endpoint):
    endpoint.respond = lambda body: (200, {"object": "error", "message": "no choices"})
    with pytest.raises(EndpointError, match="without a message"):
        Endpoint(endpoint.url, retries=0, backoff=0).chat({"model": "m", "messages": []})


@pytest.mark.parametrize("field", ["reasoning", "reasoning_content"])
def test_the_reasoning_field_is_read_under_its_current_and_its_earlier_name(endpoint, field):
    message = {"content": "", field: "thought"}
    endpoint.respond = lambda body: (200, {"choices": [{"message": message, "finish_reason": "length"}]})
    reply = Endpoint(endpoint.url, retries=0, backoff=0).chat({"model": "m", "messages": []})
    assert (reply.content, reply.reasoning, reply.finish_reason, reply.usage) == ("", "thought", "length", {})


def test_manifests_and_reprs_leave_out_credentials():
    endpoint = Endpoint("https://user:secret@host.example:8443/v1?key=secret", api_key="api-key-456")
    assert endpoint.public_url() == "https://host.example:8443/v1"
    assert "api-key-456" not in repr(endpoint)
