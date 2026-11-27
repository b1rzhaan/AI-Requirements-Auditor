import json

import httpx
import pytest
from openai import OpenAI

from auditor.errors import ProviderError
from auditor.provider import OpenAIProvider
from auditor.schemas import Extraction
from auditor.settings import Settings


def provider_with_transport(handler):
    transport = httpx.MockTransport(handler)
    client = OpenAI(
        api_key="test-fixture", base_url="https://api.openai.com/v1",
        max_retries=0, http_client=httpx.Client(transport=transport),
    )
    return OpenAIProvider(Settings(api_key="test-fixture", model="model-from-env"), client=client)


def mock_response(content, status="completed"):
    return {
        "id": "resp_unit",
        "object": "response",
        "created_at": 0,
        "model": "model-returned-by-provider",
        "status": status,
        "error": None,
        "output": [{
            "type": "message",
            "id": "msg_unit",
            "role": "assistant",
            "status": "completed",
            "content": [content],
        }],
        "usage": {"input_tokens": 42, "output_tokens": 15, "total_tokens": 57},
    }


def test_real_sdk_constructs_strict_structured_request():
    payload = '{"blocks":[{"id":"B0001","text":"Synthetic input"}]}'

    def handler(request):
        sent = json.loads(request.content)
        assert request.url == "https://api.openai.com/v1/responses"
        assert sent["model"] == "model-from-env" and sent["store"] is False
        assert sent["instructions"] == "Instructions from application"
        assert sent["input"] == [{"role": "user", "content": payload}]
        fmt = sent["text"]["format"]
        assert fmt["type"] == "json_schema" and fmt["strict"] is True
        assert fmt["schema"]["additionalProperties"] is False
        data = {"requirements": [], "uncertain_block_ids": []}
        return httpx.Response(200, json=mock_response({
            "type": "output_text", "text": json.dumps(data), "annotations": [],
        }))

    with provider_with_transport(handler) as provider:
        output, metadata = provider.request("extract", "Instructions from application", payload, Extraction)
    assert output == Extraction(requirements=[], uncertain_block_ids=[])
    assert (metadata.model, metadata.input_tokens, metadata.output_tokens) == (
        "model-returned-by-provider", 42, 15,
    )


@pytest.mark.parametrize(
    "kind", ["authentication", "rate_limit", "timeout", "invalid", "refusal", "malformed_body"]
)
def test_provider_errors_are_safe(kind):
    def handler(request):
        if kind == "timeout":
            raise httpx.ReadTimeout("PRIVATE_CANARY", request=request)
        if kind in {"authentication", "rate_limit"}:
            code = 401 if kind == "authentication" else 429
            return httpx.Response(code, json={"error": {"message": "PRIVATE_CANARY"}})
        if kind == "refusal":
            return httpx.Response(200, json=mock_response({"type": "refusal", "refusal": "PRIVATE_CANARY"}))
        if kind == "malformed_body":
            return httpx.Response(200, json="PRIVATE_CANARY")
        return httpx.Response(200, json=mock_response({
            "type": "output_text", "text": "PRIVATE_CANARY", "annotations": [],
        }))

    with provider_with_transport(handler) as provider, pytest.raises(ProviderError) as caught:
        provider.request("extract", "instructions", "{}", Extraction)
    assert "PRIVATE_CANARY" not in str(caught.value)


def test_model_and_key_loaded_from_dotenv_without_leaking_key(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    path = tmp_path / ".env"
    path.write_text("OPENAI_API_KEY=test-fixture\nOPENAI_MODEL=some-model-123\n", encoding="utf-8")
    settings = Settings.load(path)
    assert settings.model == "some-model-123"
    assert "test-fixture" not in repr(settings)
