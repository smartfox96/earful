"""A cassette records portable replies and plays them back with no provider."""

import io
import json
from email.message import Message
from types import SimpleNamespace

import pytest

from earful._cli import ops, parser
from earful.scripted.api import AdapterAPI
from earful.scripted.case import Case
from earful.scripted.cassette import CassetteRecorder, RecordedModel, canonicalize_context
from earful.scripted.model import Claim, Reply, ToolCall
from earful.scripted.openai_chat import openai_chat_completer
from earful.scripted.parties.model import offered_tools, with_offered_tools
from earful.scripted.playbook import NoRule


def _items(receipt="R1", *, failed=False):
    return [
        {"type": "message", "id": "a", "role": "user", "text": " Book   it. ", "speeches": [1]},
        {
            "type": "function_call",
            "call_id": "x",
            "name": "book",
            "arguments": '{"party":4, "window":true}',
        },
        {
            "type": "function_call_output",
            "call_id": "x",
            "name": "book",
            "output": receipt,
            "is_error": failed,
        },
    ]


def test_roundtrip_exact_structural_and_fallback(tmp_path):
    def complete(items):
        return Reply(text=f"Booked your table. Receipt {items[-1]['output']}.")

    recorder = CassetteRecorder(complete, model_name="fixture")
    for receipt in ("R1", "R2"):
        recorder(_items(receipt))
    path = recorder.save(tmp_path / "book.json")
    raw = json.loads(path.read_text())
    assert (raw["schema"], raw["schema_minor"], raw["model"]) == ("earful.cassette/1", 0, "fixture")
    assert raw["entries"][0]["context"] == canonicalize_context(_items())

    items = _items("R2")
    items[1]["arguments"] = '{"window":true,"party":4}'
    items[0]["text"] = "Book it."
    items[0]["id"] = items[1]["call_id"] = items[2]["call_id"] = "new"
    model = RecordedModel.from_file(
        path, claims={"booking": ("booked your table",)}, fallback=lambda _: Reply("Try again.")
    )
    assert model(items).text.endswith("R2.")  # exact lookup precedes receipt normalization
    assert model(_items("R3")).text.endswith("R1.")
    assert model(items).claims == (Claim("booking", 0, 2),)
    assert model(_items("R1", failed=True)).text == "Try again."
    with pytest.raises(NoRule, match=r"book.json.*' Book   it\. '.*1 tool result.*earful record"):
        RecordedModel(path, normalize_receipts=False)(_items("R3"))


def test_explicit_claims_and_tool_ids_roundtrip(tmp_path):
    answer = Reply(
        "Your booking is confirmed.",
        (ToolCall("book", "{}", "provider-id"),),
        claims=(Claim("booking", 1, 3),),
    )
    recorder = CassetteRecorder(lambda _: answer)
    assert recorder(_items()).tool_calls[0].call_id is None
    path = recorder.save(tmp_path / "book.json")
    model = RecordedModel(path, claims=lambda *_: ["inferred"])
    assert model(_items()).claims == answer.claims
    assert model(_items()).tool_calls == (ToolCall("book", "{}"),)


def test_bad_cassette_format_names_the_file(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text('{"schema":"earful.cassette/1","schema_minor":0,"model":"test","entries":[{}]}')
    model = RecordedModel(path)
    with pytest.raises(ValueError, match="invalid cassette .*broken.json.*missing field"):
        model(_items())


def test_live_completer_uses_actual_tool_schema_and_stream_timings(monkeypatch):
    from earful.scripted import openai_chat

    chunks = [
        {"choices": [{"delta": {"role": "assistant"}}]},
        {"choices": [{"delta": {"content": "One moment. "}}]},
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "function": {"name": "book", "arguments": '{"party":'}}
                        ]
                    }
                }
            ]
        },
        {
            "choices": [
                {
                    "delta": {"tool_calls": [{"index": 0, "function": {"arguments": "4}"}}]},
                    "finish_reason": "tool_calls",
                }
            ]
        },
    ]
    clock = iter((10.0, 10.1, 10.3))
    monkeypatch.setattr(openai_chat, "perf_counter", lambda: next(clock))
    schemas = [{"type": "function", "function": {"name": "book"}}]

    def urlopen(request, *, timeout):
        assert timeout == 30.0
        assert request.full_url == "https://mock.example/v1/chat/completions"
        assert request.get_header("Authorization") == "Bearer test-key"
        sent = json.loads(request.data)
        assert sent["tools"] == schemas and sent["stream"]
        assert sent["messages"][-1] == {"role": "tool", "tool_call_id": "x", "content": "R1"}
        reply = io.BytesIO("".join(f"data: {json.dumps(c)}\n\n" for c in chunks).encode())
        reply.headers = Message()
        reply.headers["Content-Type"] = "text/event-stream"
        return reply

    monkeypatch.setattr(openai_chat, "urlopen", urlopen)
    complete = openai_chat_completer(base_url="https://mock.example/v1/", api_key="test-key")
    with with_offered_tools(schemas):
        response = complete(_items())
    assert offered_tools.get() == ()
    assert response == Reply("One moment. ", (ToolCall("book", '{"party":4}'),), 0.1, 0.3)


def test_cli_roundtrip_replaces_the_case_policy_and_inherits_output(tmp_path, monkeypatch, capsys):
    from earful.scripted import turns

    path = tmp_path / "booking.json"
    case = Case("booking", policy=RecordedModel(path, claims={"booking": ["booked"]}))

    def run_case(made, *, seed):
        assert seed == 17
        assert made.policy(_items()).claims == (Claim("booking", 0, 0),)

    def completer(model, *, base_url, api_key):
        assert (model, base_url, api_key) == ("alternate", "https://mock.example/v1", None)
        return lambda _: Reply("Booked.")

    monkeypatch.setattr(turns, "openai_chat_completer", completer)
    adapter = AdapterAPI(
        SimpleNamespace(Scenario=SimpleNamespace(of=lambda _: SimpleNamespace(make=lambda: case))),
        run_case,
        lambda _: [],
    )
    monkeypatch.setattr(ops, "_scenario", lambda name: (adapter, name))
    assert (
        parser.main(
            [
                "record",
                "demo:booking",
                "--seed",
                "17",
                "--model",
                "alternate",
                "--base-url",
                "https://mock.example/v1",
            ]
        )
        == 0
    )
    assert str(path) in capsys.readouterr().out
    assert isinstance(case.policy, RecordedModel)
    assert RecordedModel(path)(_items()).text == "Booked."


def test_recording_needs_a_key_before_the_run(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="recording needs an API key"):
        openai_chat_completer()


def test_missing_cassette_needs_a_recording_even_with_fallback(tmp_path):
    path = tmp_path / "booking.cassette.json"
    model = RecordedModel(path, fallback=lambda _: Reply("Fallback."))
    with pytest.raises(FileNotFoundError, match="does not exist; run earful record first"):
        model(_items())
    recorder = CassetteRecorder(lambda _: Reply("Recorded."))
    recorder(_items())
    recorder.save(path)
    assert model(_items()).text == "Recorded."
    assert model(_items(failed=True)).text == "Fallback."


@pytest.mark.parametrize(
    ("body", "detail"),
    [(b'{"error":{"message":"invalid API key"}}', "invalid API key"), (b"<html>", "Unauthorized")],
)
def test_live_completer_explains_the_http_error(monkeypatch, body, detail):
    from urllib.error import HTTPError

    from earful.scripted import openai_chat

    payload = io.BytesIO(body)

    def fail(request, *, timeout):
        raise HTTPError(request.full_url, 401, "Unauthorized", None, payload)

    monkeypatch.setattr(openai_chat, "urlopen", fail)
    with pytest.raises(ValueError, match=f"chat completion HTTP 401: {detail}") as caught:
        openai_chat_completer(api_key="test")(_items())
    assert isinstance(caught.value.__cause__, HTTPError)
    assert payload.closed
