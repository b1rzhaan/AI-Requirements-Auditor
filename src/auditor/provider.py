import logging
from contextlib import AbstractContextManager
from threading import Lock
from time import monotonic, sleep
from typing import Protocol, TypeVar

import httpx
from openai import (
    APIConnectionError,
    APIError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    DefaultHttpxClient,
    OpenAI,
    RateLimitError,
)
from openai.types.responses import ParsedResponse
from pydantic import ValidationError

from auditor.errors import ProviderError
from auditor.schemas import ModelCall, Schema
from auditor.settings import Settings

ResponseT = TypeVar("ResponseT", bound=Schema)


class Provider(Protocol):
    model: str

    def request(
        self, stage: str, instructions: str, payload: str, schema: type[ResponseT]
    ) -> tuple[ResponseT, ModelCall]: ...


def _quiet_logs(*namespaces: str) -> None:
    for namespace in namespaces:
        logger = logging.getLogger(namespace)
        logger.setLevel(logging.CRITICAL + 1)
        logger.propagate = False


class RequestPacer:
    def __init__(self, interval: float):
        self.interval = interval
        self.last_started = -interval
        self._lock = Lock()

    def wait(self) -> None:
        with self._lock:
            remaining = self.interval - (monotonic() - self.last_started)
            if remaining > 0:
                sleep(remaining)
            self.last_started = monotonic()


class OpenAIProvider:
    name = "openai"
    def __init__(self, settings: Settings, *, client: OpenAI | None = None):
        self.model = settings.model
        self._max_output_tokens = settings.max_output_tokens
        # Suppress SDK debug output even when OPENAI_LOG is set externally.
        _quiet_logs("openai", "httpx", "httpcore")

        self._client = client or OpenAI(
            api_key=settings.api_key.get_secret_value(),
            base_url="https://api.openai.com/v1",
            timeout=settings.timeout_seconds,
            max_retries=1,
            http_client=DefaultHttpxClient(trust_env=False, follow_redirects=False),
        )

    def __enter__(self) -> "OpenAIProvider":
        return self

    def __exit__(self, *exc: object) -> None:
        self._client.close()

    def request(
        self, stage: str, instructions: str, payload: str, schema: type[ResponseT]
    ) -> tuple[ResponseT, ModelCall]:
        try:
            response = self._client.responses.parse(
                model=self.model,
                instructions=instructions,
                input=[{"role": "user", "content": payload}],
                text_format=schema,
                max_output_tokens=self._max_output_tokens,
                store=False,
            )
        except APITimeoutError:
            raise ProviderError(f"OpenAI: превышено время ожидания на стадии «{stage}».") from None
        except AuthenticationError:
            raise ProviderError("OpenAI отклонил авторизацию. Проверьте ключ и проект.") from None
        except RateLimitError:
            raise ProviderError("OpenAI ограничил частоту запросов либо исчерпана квота.") from None
        except APIConnectionError:
            raise ProviderError("Не удалось установить соединение с OpenAI.") from None
        except APIStatusError as error:
            raise ProviderError(f"OpenAI вернул HTTP {error.status_code} на стадии «{stage}».") from None
        except (APIError, ValidationError, ValueError, TypeError, AttributeError, KeyError):
            raise ProviderError(f"Некорректный ответ OpenAI на стадии «{stage}».") from None
        if (not isinstance(response, ParsedResponse) or response.status != "completed"
                or not isinstance(response.output_parsed, schema)):
            raise ProviderError(
                f"OpenAI не вернул полный структурированный результат на стадии «{stage}»."
            )
        usage = response.usage
        return response.output_parsed, ModelCall(
            stage=stage, model=response.model, provider="openai",
            input_tokens=usage.input_tokens if usage else None,
            output_tokens=usage.output_tokens if usage else None,
        )


class GeminiProvider:
    name = "gemini"
    _BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"

    def __init__(self, settings: Settings, *, client: httpx.Client | None = None):
        self.model = settings.model
        self._api_key = settings.api_key
        self._max_output_tokens = settings.max_output_tokens
        self._pacer = RequestPacer(settings.min_interval_seconds)
        _quiet_logs("httpx", "httpcore")
        self._client = client or httpx.Client(
            timeout=settings.timeout_seconds, trust_env=False, follow_redirects=False,
        )

    def __enter__(self) -> "GeminiProvider":
        return self

    def __exit__(self, *exc: object) -> None:
        self._client.close()

    def request(
        self, stage: str, instructions: str, payload: str, schema: type[ResponseT],
    ) -> tuple[ResponseT, ModelCall]:
        started = monotonic()
        for attempt in range(1, 4):
            self._pacer.wait()
            response = self._send(instructions, payload, schema, stage)
            if response.status_code not in {500, 503, 504} or attempt == 3:
                break
            sleep(4 * attempt)
        if not response.is_success:
            self._raise_http_error(response, stage)
        return self._parse(response, stage, schema, attempt, monotonic() - started)

    def _send(self, instructions: str, payload: str, schema: type[Schema], stage: str) -> httpx.Response:
        try:
            return self._client.post(
                f"{self._BASE_URL}/{self.model}:generateContent",
                headers={"x-goog-api-key": self._api_key.get_secret_value()},
                json={
                    "systemInstruction": {"parts": [{"text": instructions}]},
                    "contents": [{"role": "user", "parts": [{"text": payload}]}],
                    "generationConfig": {
                        "responseMimeType": "application/json",
                        "responseJsonSchema": schema.model_json_schema(),
                        "maxOutputTokens": self._max_output_tokens,
                    },
                },
            )
        except httpx.TimeoutException:
            raise ProviderError(f"Gemini: превышено время ожидания на стадии «{stage}».") from None
        except httpx.RequestError:
            raise ProviderError("Не удалось установить соединение с Gemini.") from None
        except (TypeError, ValueError):
            raise ProviderError("Некорректная конфигурация запроса Gemini.") from None

    def _parse(
        self, response: httpx.Response, stage: str, schema: type[ResponseT],
        attempts: int, duration: float,
    ) -> tuple[ResponseT, ModelCall]:
        try:
            envelope = response.json()
            candidates = envelope.get("candidates") or []
            if not candidates or candidates[0].get("finishReason") != "STOP":
                raise ProviderError(
                    f"Gemini не вернул полный структурированный результат на стадии «{stage}»."
                )
            parts = candidates[0]["content"]["parts"]
            text = "".join(part["text"] for part in parts if "text" in part and not part.get("thought"))
            parsed = schema.model_validate_json(text)
            usage = envelope.get("usageMetadata") or {}
            candidates_tokens = usage.get("candidatesTokenCount")
            thoughts_tokens = usage.get("thoughtsTokenCount")
            output_tokens = None
            if candidates_tokens is not None or thoughts_tokens is not None:
                output_tokens = (candidates_tokens or 0) + (thoughts_tokens or 0)
            return parsed, ModelCall(
                stage=stage, model=envelope.get("modelVersion") or self.model, provider="gemini",
                input_tokens=usage.get("promptTokenCount"), output_tokens=output_tokens,
                attempts=attempts, duration_seconds=round(duration, 3),
            )
        except (ValueError, TypeError, AttributeError, KeyError):
            raise ProviderError(f"Некорректный ответ Gemini на стадии «{stage}».") from None

    @staticmethod
    def _raise_http_error(response: httpx.Response, stage: str) -> None:
        status = response.status_code
        if status == 400:
            try:
                details = response.json()["error"].get("details", [])
                if any(detail.get("reason") == "API_KEY_INVALID" for detail in details):
                    raise ProviderError("Gemini отклонил API-ключ. Проверьте ключ и проект.")
            except (ValueError, TypeError, AttributeError, KeyError):
                pass
        messages = {
            401: "Gemini отклонил авторизацию. Проверьте ключ и проект.",
            403: "Gemini запретил доступ. Проверьте разрешения ключа и проекта.",
            404: "Модель Gemini недоступна для указанного проекта или API.",
            429: "Gemini ограничил частоту запросов либо исчерпана квота.",
        }
        raise ProviderError(messages.get(status, f"Gemini вернул HTTP {status} на стадии «{stage}»."), status_code=status)


def open_provider(settings: Settings) -> AbstractContextManager[Provider]:
    if settings.provider == "gemini":
        return GeminiProvider(settings)
    if settings.provider in {"groq", "claude"}:
        from auditor.aux_providers import AuxiliaryProvider
        return AuxiliaryProvider(settings)
    return OpenAIProvider(settings)
