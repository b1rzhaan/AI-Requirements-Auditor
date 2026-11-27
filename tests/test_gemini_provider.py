import json

import httpx
import pytest

from auditor.errors import ConfigurationError, ProviderError
from auditor.provider import GeminiProvider, open_provider
from auditor.schemas import Extraction, ItemReview, SetReview
from auditor.settings import Settings


def gemini_with_transport(handler) -> GeminiProvider:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    settings = Settings(provider="gemini", api_key="test-gemini-key", model="gemini-3.5-flash-lite")
    return GeminiProvider(settings, client=client)


@pytest.mark.parametrize(
    ("schema", "result"),
    [
        (Extraction, {"requirements": [], "uncertain_block_ids": []}),
        (ItemReview, {"assessments": [], "findings": []}),
        (SetReview, {"assessments": [], "findings": [], "questions": []}),
    ],
)
def test_gemini_structured_request_and_usage(schema, result):
    payload = '{"blocks":[{"id":"B001","text":"Synthetic fixture"}]}'

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            "gemini-3.5-flash-lite:generateContent"
        )
        assert request.headers["x-goog-api-key"] == "test-gemini-key"
        body = json.loads(request.content)
        assert body["systemInstruction"] == {"parts": [{"text": "application instructions"}]}
        assert body["contents"] == [{"role": "user", "parts": [{"text": payload}]}]
        assert body["generationConfig"] == {
            "responseMimeType": "application/json",
            "responseJsonSchema": schema.model_json_schema(),
            "maxOutputTokens": 12000,
        }
        return httpx.Response(200, json={
            "modelVersion": "gemini-3.5-flash-lite-test",
            "candidates": [{
                "finishReason": "STOP",
                "content": {"parts": [
                    {"thought": True, "text": "not the final output"},
                    {"text": json.dumps(result)},
                ]},
            }],
            "usageMetadata": {
                "promptTokenCount": 32, "candidatesTokenCount": 11, "thoughtsTokenCount": 7,
            },
        })

    with gemini_with_transport(handler) as provider:
        parsed, call = provider.request("test", "application instructions", payload, schema)

    assert parsed.model_dump() == result
    assert call.provider == "gemini" and call.model == "gemini-3.5-flash-lite-test"
    assert (call.input_tokens, call.output_tokens) == (32, 18)


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("key", "отклонил API-ключ"),
        ("quota", "квота"),
        ("timeout", "ожидания"),
        ("output", "полный структурированный результат"),
        ("schema", "Некорректный ответ"),
    ],
)
def test_gemini_failures_do_not_show_raw_response(kind, expected):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if kind == "key":
            return httpx.Response(400, json={"error": {
                "message": "PRIVATE_CANARY", "details": [{"reason": "API_KEY_INVALID"}],
            }})
        if kind == "quota":
            return httpx.Response(429, json={"error": {"message": "PRIVATE_CANARY"}})
        if kind == "timeout":
            raise httpx.ReadTimeout("PRIVATE_CANARY", request=request)
        return httpx.Response(200, json={"candidates": [{
            "finishReason": "MAX_TOKENS" if kind == "output" else "STOP",
            "content": {"parts": [{"text": "PRIVATE_CANARY"}]},
        }]})

    with gemini_with_transport(handler) as provider, pytest.raises(ProviderError, match=expected) as error:
        provider.request("test", "instructions", "{}", Extraction)
    assert calls == 1
    assert "PRIVATE_CANARY" not in str(error.value)


def test_gemini_selected_by_dotenv(tmp_path, monkeypatch):
    for name in ("AUDITOR_PROVIDER", "GEMINI_API_KEY", "GEMINI_MODEL"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / ".env"
    path.write_text("AUDITOR_PROVIDER=gemini\nOPENAI_API_KEY=openai-fixture\n", encoding="utf-8")
    with pytest.raises(ConfigurationError, match="GEMINI_API_KEY отсутствует"):
        Settings.load(path)

    path.write_text(
        path.read_text(encoding="utf-8") + "GEMINI_API_KEY=gemini-fixture\n", encoding="utf-8",
    )
    settings = Settings.load(path)
    assert settings.model == "gemini-3.5-flash-lite"
    assert settings.api_key.get_secret_value() == "gemini-fixture"
    with open_provider(settings) as provider:
        assert isinstance(provider, GeminiProvider)


def test_gemini_retries_transient_stages_and_counts_attempts(monkeypatch):
    from auditor import provider as module

    attempts = 0
    monkeypatch.setattr(module, "sleep", lambda delay: None)

    def handler(request):
        nonlocal attempts
        attempts += 1
        if attempts != 3:
            return httpx.Response(503)
        return httpx.Response(200, json={"candidates": [{
            "finishReason": "STOP",
            "content": {"parts": [{"text": '{"requirements":[],"uncertain_block_ids":[]}'}]},
        }]})

    with gemini_with_transport(handler) as provider:
        _, metrics = provider.request("test", "instructions", "{}", Extraction)
    assert attempts == metrics.attempts == 3
