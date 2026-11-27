import os
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values
from pydantic import Field, SecretStr, ValidationError, model_validator

from auditor.errors import ConfigurationError
from auditor.schemas import Schema


ProviderName = Literal["openai", "gemini", "groq", "claude"]
DEFAULT_MODELS = {
    "openai": "gpt-5.4-mini-2026-03-17",
    "gemini": "gemini-3.5-flash-lite",
    "groq": "qwen/qwen3.8-27b",
    "claude": "claude-haiku-5-5",
}


def local_configuration(env_file: Path = Path(".env")) -> dict[str, str | None]:
    try:
        return dotenv_values(env_file, interpolate=False, encoding="utf-8-sig")
    except (OSError, UnicodeError):
        raise ConfigurationError("Не удалось прочитать локальный файл .env.") from None


class Settings(Schema):
    provider: ProviderName = "openai"
    api_key: SecretStr
    model: str = Field(min_length=1, max_length=150, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._:/-]*$")
    timeout_seconds: float = Field(default=75, ge=5, le=180)
    max_output_tokens: int = Field(default=12000, ge=1000, le=24000)
    min_interval_seconds: float = Field(default=0, ge=0, le=30)

    @model_validator(mode="after")
    def verify_model_path(self):
        if self.provider == "gemini" and ("/" in self.model or ":" in self.model):
            raise ValueError("Gemini ожидает идентификатор модели без разделителей пути.")
        return self

    @classmethod
    def load(cls, env_file: Path = Path(".env"), *, provider: str | None = None) -> "Settings":
        values = local_configuration(env_file)

        def setting(name: str, default: str = "") -> str:
            return (os.environ.get(name, values.get(name, default)) or "").strip()

        provider = (provider or setting("AUDITOR_PROVIDER", "openai")).lower()
        if provider not in DEFAULT_MODELS:
            raise ConfigurationError("Провайдер должен быть gemini, openai, groq или claude.")
        prefix = "ANTHROPIC" if provider == "claude" else provider.upper()
        key_name = f"{prefix}_API_KEY"
        key = setting(key_name)
        if not key or key in {f"your_{provider}_api_key_here", "your_api_key_here"}:
            raise ConfigurationError(f"{key_name} отсутствует. Укажите ключ в .env или окружении.")
        try:
            return cls(
                provider=provider,
                api_key=key,
                model=setting(f"{prefix}_MODEL", DEFAULT_MODELS[provider]),
                timeout_seconds=setting(f"{prefix}_TIMEOUT_SECONDS", "75"),
                max_output_tokens=setting(f"{prefix}_MAX_OUTPUT_TOKENS", "12000"),
                min_interval_seconds=setting(f"{prefix}_MIN_INTERVAL_SECONDS", "12.5" if provider in {"gemini", "groq"} else "0"),
            )
        except ValidationError:
            raise ConfigurationError(f"Некорректные параметры {prefix} в .env или окружении.") from None
