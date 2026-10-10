"""Environment-backed configuration, validated when a graph is constructed."""

from pydantic import Field, SecretStr 
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AGENT_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # openai_api_key: SecretStr | None = Field(default=None, validation_alias="OPENAI_API_KEY")
    model: str = Field(default="openai/gpt-oss-120b", min_length=1)
    litellm_base_url: str = Field(
        default="https://ds.t2.sa/litellm/groq", validation_alias="LITELLM_BASE_URL", min_length=1
    )
    litellm_api_key: SecretStr | None = Field(
        default=None, validation_alias="LITELLM_API_KEY"
    )
    translator_model: str | None = None
    temperature: int = Field(default=0)
    model_timeout_seconds: float = Field(default=60, gt=0)
    model_max_retries: int = Field(default=2, ge=0)
    recursion_limit: int = Field(default=25, ge=2)
