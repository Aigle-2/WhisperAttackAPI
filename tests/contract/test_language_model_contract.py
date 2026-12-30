"""Contract tests: every ``LanguageModel`` adapter against a local HTTP server (ADR-0013)."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from vaivox.application.ports import LanguageModel, LanguageModelError
from vaivox.infrastructure.llm.anthropic import AnthropicModel
from vaivox.infrastructure.llm.http_json import parse_choice
from vaivox.infrastructure.llm.openai_compatible import OpenAICompatibleModel

CHOICES = ("C1", "C2", "NONE")
KEY = "sk-secret-value"


def _openai_reply(text):
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


def _anthropic_reply(text, stop_reason="end_turn"):
    return {
        "stop_reason": stop_reason,
        "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": text}],
    }


ADAPTERS = {
    "openai": (OpenAICompatibleModel, _openai_reply, "/v1/chat/completions"),
    "anthropic": (AnthropicModel, _anthropic_reply, "/v1/messages"),
}


@pytest.fixture
def server():
    """A server that replays ``replies`` and keeps what it received in ``requests``."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.server.requests.append((self.path, dict(self.headers), body))
            status, reply, delay = self.server.replies.pop(0)
            time.sleep(delay)
            payload = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
            try:
                self.send_response(status)
                if status == 302:
                    self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except OSError:
                pass  # the client gave up first (timeout test)

        def log_message(self, *args):
            pass

    instance = HTTPServer(("127.0.0.1", 0), Handler)
    instance.requests = []
    instance.replies = []
    instance.reply = lambda reply, status=200, delay=0.0: instance.replies.append(
        (status, reply, delay)
    )
    thread = threading.Thread(target=instance.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    yield instance
    instance.shutdown()
    thread.join()
    instance.server_close()


@pytest.fixture(params=sorted(ADAPTERS))
def adapter(request, server):
    cls, reply, path = ADAPTERS[request.param]

    def build(**overrides):
        options = {
            "name": "test/model",
            "model": "the-model",
            "base_url": f"http://127.0.0.1:{server.server_port}/v1/",
            "api_key": KEY,
            "timeout": 2.0,
        }
        return cls(**{**options, **overrides})

    return request.param, build, reply, path


def test_returns_the_choice_and_sends_the_request(server, adapter):
    _name, build, reply, path = adapter
    server.reply(reply('{"choice": "C2"}'))
    model = build()

    assert isinstance(model, LanguageModel)
    assert model.name == "test/model"
    assert model.choose("the rules", "the question", CHOICES) == "C2"
    requested_path, headers, body = server.requests[0]
    assert requested_path == path
    assert body["model"] == "the-model"
    assert "the rules" in json.dumps(body)
    assert "the question" in json.dumps(body)
    assert KEY in json.dumps(headers)
    assert KEY not in json.dumps(body)
    assert not headers["User-Agent"].startswith("Python-urllib")


def test_generate_returns_the_object_and_sends_the_schema(server, adapter):
    _name, build, reply, _path = adapter
    schema = {"type": "object", "properties": {"lines": {"type": "array"}}}
    server.reply(reply('Here: {"lines": ["1. a / b"]}'))
    assert build().generate("s", "u", schema, 2.0) == {"lines": ["1. a / b"]}
    assert json.dumps(schema) in json.dumps(server.requests[0][2])


def test_generate_uses_its_own_timeout(server, adapter):
    _name, build, reply, _path = adapter
    server.reply(reply("{}"), delay=0.3)
    assert build(timeout=0.05).generate("s", "u", {}, 2.0) == {}


def test_generate_rejects_a_reply_without_an_object(server, adapter):
    _name, build, reply, _path = adapter
    server.reply(reply("sorry"))
    with pytest.raises(LanguageModelError, match="unusable answer"):
        build().generate("s", "u", {}, 2.0)


def test_no_key_sends_no_credentials(server, adapter):
    _name, build, reply, _path = adapter
    server.reply(reply('{"choice": "C1"}'))
    build(api_key="").choose("s", "u", CHOICES)
    headers = {name.lower() for name in server.requests[0][1]}
    assert not headers & {"authorization", "x-api-key"}


def test_extra_body_is_merged(server, adapter):
    _name, build, reply, _path = adapter
    server.reply(reply('{"choice": "C1"}'))
    build(extra_body={"temperature": 0}).choose("s", "u", CHOICES)
    assert server.requests[0][2]["temperature"] == 0


@pytest.mark.parametrize("text", ["", "I would say the first one.", '{"choice": "C9"}'])
def test_an_unusable_answer_is_an_error(server, adapter, text):
    _name, build, reply, _path = adapter
    server.reply(reply(text))
    with pytest.raises(LanguageModelError, match="unusable answer"):
        build().choose("s", "u", CHOICES)


@pytest.mark.parametrize("body", [b"<html>", {"unexpected": True}, ["list"]])
def test_an_unexpected_reply_is_an_error(server, adapter, body):
    _name, build, _reply, _path = adapter
    server.reply(body)
    with pytest.raises(LanguageModelError):
        build().choose("s", "u", CHOICES)


def test_an_http_error_shows_the_provider_message_but_not_the_key(server, adapter):
    _name, build, _reply, _path = adapter
    server.reply({"error": {"message": "invalid credentials"}}, status=401)
    with pytest.raises(LanguageModelError, match="HTTP 401: invalid credentials") as caught:
        build().choose("s", "u", CHOICES)
    assert KEY not in str(caught.value)
    assert len(server.requests) == 1


def test_a_redirect_is_not_followed(server, adapter):
    _name, build, _reply, _path = adapter
    server.reply({}, status=302)
    with pytest.raises(LanguageModelError, match="HTTP 302"):
        build().choose("s", "u", CHOICES)
    assert len(server.requests) == 1


def test_a_slow_provider_times_out(server, adapter):
    _name, build, reply, _path = adapter
    server.reply(reply('{"choice": "C1"}'), delay=0.4)
    with pytest.raises(LanguageModelError, match="timed out"):
        build(timeout=0.1).choose("s", "u", CHOICES)


def test_openai_compatible_drops_the_schema_once_refused(server):
    model = OpenAICompatibleModel(
        name="x/y",
        model="m",
        base_url=f"http://127.0.0.1:{server.server_port}/v1",
        api_key=KEY,
        timeout=2.0,
        effort="low",
    )
    server.reply({"error": "response_format is not supported"}, status=400)
    server.reply(_openai_reply('```json\n{"choice": "C1"}\n```'))
    server.reply(_openai_reply("NONE"))

    assert model.choose("s", "u", CHOICES) == "C1"
    assert model.choose("s", "u", CHOICES) == "NONE"
    assert ["response_format" in body for _, _, body in server.requests] == [True, False, False]
    assert all(body["reasoning_effort"] == "low" for _, _, body in server.requests)


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens", "schema_enforcement_failed"])
def test_anthropic_ignores_the_text_of_an_unfinished_reply(server, stop_reason):
    model = AnthropicModel(
        name="x/y",
        model="m",
        base_url=f"http://127.0.0.1:{server.server_port}/v1",
        api_key=KEY,
        timeout=2.0,
    )
    server.reply(_anthropic_reply('{"choice": "C1"}', stop_reason))
    with pytest.raises(LanguageModelError, match=stop_reason):
        model.choose("s", "u", CHOICES)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('{"choice": "C1"}', "C1"),
        ('<think>{"choice": "C1"}? No.</think>{"choice": "NONE"}', "NONE"),
        ('Reasoning {not json} then {"choice": "c2"}', "C2"),
        (" C2. ", "C2"),
    ],
)
def test_parse_choice_reads_wrapped_answers(text, expected):
    assert parse_choice(text, CHOICES) == expected
