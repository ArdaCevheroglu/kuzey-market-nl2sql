"""Model istemcileri, yerel bir sahte sunucuya karşı."""

from __future__ import annotations

import re

import pytest
from conftest import ROOT

from nl2sql import llm
from nl2sql.prompt import PLAN_SCHEMA

CHAT_REPLY = {
    "choices": [{"message": {"content": "{}"}}],
    "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 150},
}


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    waits = []
    monkeypatch.setattr(llm.time, "sleep", waits.append)
    return waits


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, "local"),
        ({"GEMINI_API_KEY": "x"}, "gemini"),
        ({"ANTHROPIC_API_KEY": "x"}, "anthropic"),
        ({"GEMINI_API_KEY": "x", "ANTHROPIC_API_KEY": "x", "LLM_PROVIDER": "Anthropic"}, "anthropic"),
        ({"GEMINI_API_KEY": "x", "LLM_PROVIDER": "local"}, "local"),
        ({"LLM_BASE_URL": "http://localhost:11434/v1", "GEMINI_API_KEY": "x"}, "local"),
    ],
)
def test_provider_comes_from_the_environment(env, expected):
    assert llm.choose_provider(env).name == expected


@pytest.mark.parametrize("env", [{"LLM_PROVIDER": "gemini"}, {"LLM_PROVIDER": "yok"}])
def test_missing_key_or_unknown_provider_is_reported(env):
    with pytest.raises(llm.LLMError):
        llm.connect(env)


def test_gemini_request(http_server):
    http_server.replies = [(200, CHAT_REPLY)]
    client = llm.connect({"GEMINI_API_KEY": "gizli", "LLM_PROVIDER": "gemini", "LLM_BASE_URL": f"{http_server.url}/v1/"})
    completion = client.complete("sistem", "soru")
    assert (completion.text, completion.input_tokens, completion.output_tokens) == ("{}", 100, 50)
    path, headers, body = http_server.requests[0]
    assert path == "/v1/chat/completions" and headers["Authorization"] == "Bearer gizli"
    assert body["response_format"]["json_schema"]["schema"] == PLAN_SCHEMA
    assert [message["role"] for message in body["messages"]] == ["system", "user"]


def test_temporary_errors_are_retried(http_server, no_waiting):
    http_server.replies = [(429, {}), (503, {}), (200, CHAT_REPLY)]
    client = llm.connect({"LLM_BASE_URL": http_server.url})
    assert client.complete("s", "u").text == "{}"
    assert no_waiting == [2.0, 4.0]


def test_retries_end(http_server):
    http_server.replies = [(500, {})] * 20
    with pytest.raises(llm.LLMError, match="HTTP 500"):
        llm.connect({"LLM_BASE_URL": http_server.url}).complete("s", "u")
    assert len(http_server.requests) == llm.MAX_TRIES


def test_permanent_errors_are_not_retried(http_server):
    http_server.replies = [(401, {"error": "anahtar geçersiz"})]
    with pytest.raises(llm.LLMError, match="HTTP 401"):
        llm.connect({"LLM_BASE_URL": http_server.url}).complete("s", "u")
    assert len(http_server.requests) == 1


def test_server_without_schema_support_is_asked_again_without_it(http_server):
    http_server.replies = [(400, {"error": "response_format"}), (200, CHAT_REPLY), (200, CHAT_REPLY)]
    client = llm.connect({"LLM_BASE_URL": http_server.url})
    assert [client.complete("s", "u").text for _ in range(2)] == ["{}", "{}"]
    assert ["response_format" in body for _, _, body in http_server.requests] == [True, False, False]


def test_bad_request_is_reported_when_the_schema_is_not_the_cause(http_server):
    http_server.replies = [(400, {"error": "anahtar geçersiz"})] * 4
    client = llm.connect({"LLM_BASE_URL": http_server.url})
    for expected_requests in (2, 4):
        with pytest.raises(llm.LLMError, match="HTTP 400"):
            client.complete("s", "u")
        assert len(http_server.requests) == expected_requests


def test_closed_server_fails_at_once(no_waiting):
    with pytest.raises(llm.LLMError, match="ulaşılamadı(.|\\n)*GEMINI_API_KEY"):
        llm.connect({"LLM_BASE_URL": "http://127.0.0.1:9"}).complete("s", "u")
    assert no_waiting == []


@pytest.mark.parametrize(("stop_reason", "expected"), [("end_turn", "{}"), ("max_tokens", ""), ("refusal", "")])
def test_claude_request_through_the_official_sdk(http_server, monkeypatch, stop_reason, expected):
    pytest.importorskip("anthropic")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", http_server.url)
    http_server.replies = [
        (
            200,
            {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-6",
                "content": [{"type": "text", "text": "{}"}],
                "stop_reason": stop_reason,
                "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 90, "cache_creation_input_tokens": 0},
            },
        )
    ]
    completion = llm.connect({"ANTHROPIC_API_KEY": "gizli"}).complete("sistem", "soru")
    assert (completion.text, completion.input_tokens, completion.output_tokens) == (expected, 100, 5)
    body = http_server.requests[0][2]
    assert body["output_config"]["format"]["schema"] == PLAN_SCHEMA
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"} and body["system"][0]["text"] == "sistem"


def test_no_key_is_stored_in_the_project():
    files = [p for p in ROOT.rglob("*") if p.suffix in {".py", ".json", ".md", ".txt", ".toml"} and ".venv" not in p.parts]
    pattern = re.compile(r"AIza[\w-]{20,}|sk-[\w-]{20,}")
    assert files and not [p for p in files if pattern.search(p.read_text(encoding="utf-8"))]
