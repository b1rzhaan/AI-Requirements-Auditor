from time import monotonic
from typing import TypeVar

import httpx

from auditor.errors import ProviderError
from auditor.provider import RequestPacer, _quiet_logs
from auditor.schemas import ModelCall, Schema
from auditor.settings import Settings

T = TypeVar("T", bound=Schema)

_GROQ_MODEL_RESTRICTIONS = {
    "model_permission_blocked_org": "модель запрещена настройками организации Groq",
    "model_permission_blocked_project": "модель запрещена настройками проекта Groq",
}


class AuxiliaryProvider:
    """Schema-constrained text completions for Groq and Claude."""

    def __init__(self, settings: Settings, *, client: httpx.Client | None = None):
        self.name = settings.provider
        self.model = settings.model
        self._settings = settings
        self._pacer = RequestPacer(settings.min_interval_seconds)
        _quiet_logs("httpx", "httpcore")
        self._client = client or httpx.Client(
            timeout=settings.timeout_seconds, trust_env=False, follow_redirects=False,
        )

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._client.close()

    def request(self, stage: str, instructions: str, payload: str, schema: type[T]) -> tuple[T, ModelCall]:
        shape = schema.model_json_schema()
        key = self._settings.api_key.get_secret_value()
        messages = [{"role": "user", "content": payload}]
        if self.name == "groq":
            request = {
                "model": self.model,
                "messages": [{"role": "system", "content": instructions}, *messages],
                "response_format": {"type": "json_schema", "json_schema": {
                    "name": schema.__name__, "strict": True, "schema": shape,
                }},
                "max_completion_tokens": min(self._settings.max_output_tokens, 3000),
            }
            url = "https://api.groq.com/openai/v1/chat/completions"
            headers = {"Authorization": f"Bearer {key}"}
        else:
            request = {
                "model": self.model, "system": instructions, "messages": messages,
                "max_tokens": self._settings.max_output_tokens,
                "output_config": {"format": {"type": "json_schema", "schema": shape}},
            }
            url = "https://api.anthropic.com/v1/messages"
            headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}

        started = monotonic()
        self._pacer.wait()
        try:
            response = self._client.post(url, json=request, headers=headers)
        except httpx.TimeoutException:
            raise ProviderError(f"{self.name}: истекло время ожидания на стадии «{stage}».") from None
        except (httpx.RequestError, ValueError):
            raise ProviderError(f"{self.name}: не удалось отправить запрос.") from None
        if not response.is_success:
            reason = {
                401: "авторизация отклонена",
                403: "доступ запрещён",
                404: "модель недоступна",
                429: "исчерпана квота или превышен лимит",
            }.get(response.status_code, f"HTTP {response.status_code}")
            if self.name == "groq" and response.status_code == 403:
                try:
                    code = response.json().get("error", {}).get("code")
                except (ValueError, AttributeError):
                    code = None
                if isinstance(code, str):
                    reason = _GROQ_MODEL_RESTRICTIONS.get(code, reason)
            raise ProviderError(f"{self.name}: HTTP {response.status_code} — {reason}.", status_code=response.status_code)
        try:
            parsed = response.json()
            usage = parsed.get("usage") or {}
            if self.name == "groq":
                choice = parsed["choices"][0]
                if choice["finish_reason"] != "stop":
                    raise ValueError("truncated")
                text = choice["message"]["content"]
                input_tokens, output_tokens = usage.get("prompt_tokens"), usage.get("completion_tokens")
            else:
                if parsed["stop_reason"] != "end_turn":
                    raise ValueError("truncated")
                text = "".join(item["text"] for item in parsed["content"] if item["type"] == "text")
                input_tokens, output_tokens = usage.get("input_tokens"), usage.get("output_tokens")
            return schema.model_validate_json(text), ModelCall(
                stage=stage, provider=self.name, model=parsed.get("model") or self.model,
                input_tokens=input_tokens, output_tokens=output_tokens,
                duration_seconds=round(monotonic() - started, 3),
            )
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            raise ProviderError(f"{self.name}: неполный или некорректный структурированный ответ.") from None
