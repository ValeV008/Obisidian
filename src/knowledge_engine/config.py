"""Environment configuration and conservative per-invocation provider limits."""

import os
from pathlib import Path

from pydantic import BaseModel, Field, SecretStr

from .models import Mode


class EngineError(Exception):
    """An operational failure whose message is safe for the CLI and job log."""


class Settings(BaseModel):
    database: Path
    vault: Path
    mode: Mode
    api_key: SecretStr | None = None
    model: str = "gpt-4.1-mini"
    max_source_bytes: int = Field(default=250_000, ge=1)
    max_requests: int = Field(default=150, ge=1)
    max_output_tokens: int = Field(default=180_000, ge=1)
    response_tokens: int = Field(default=2500, ge=128, le=16_384)
    max_input_bytes: int = Field(default=64_000, ge=1)
    results_per_query: int = Field(default=5, ge=1, le=25)
    max_appraisals: int = Field(default=10, ge=1, le=30)
    timeout: float = Field(default=25, gt=0, le=120)
    retries: int = Field(default=2, ge=0, le=4)

    @classmethod
    def load(cls, mode: Mode, database: Path | None, vault: Path | None) -> "Settings":
        env = os.environ
        demo = mode == Mode.DEMO
        profile = "KNOWLEDGE_DEMO" if demo else "KNOWLEDGE"
        names = {
            "max_source_bytes": "MAX_SOURCE_BYTES",
            "max_requests": "MAX_REQUESTS",
            "max_output_tokens": "MAX_OUTPUT_TOKENS",
            "response_tokens": "RESPONSE_TOKENS",
            "max_input_bytes": "MAX_INPUT_BYTES",
            "results_per_query": "RESULTS_PER_QUERY",
            "max_appraisals": "MAX_APPRAISALS",
            "timeout": "TIMEOUT",
            "retries": "RETRIES",
        }
        options = {
            setting: env[f"KNOWLEDGE_{name}"]
            for setting, name in names.items()
            if f"KNOWLEDGE_{name}" in env
        }
        return cls(
            database=database
            or Path(
                env.get(
                    f"{profile}_DB",
                    ".knowledge/demo.sqlite3" if demo else ".knowledge/engine.sqlite3",
                )
            ),
            vault=vault
            or Path(
                env.get(f"{profile}_VAULT", "DemoKnowledgeVault" if demo else "KnowledgeVault")
            ),
            mode=mode,
            api_key=None if demo else env.get("OPENAI_API_KEY") or None,
            model=env.get("KNOWLEDGE_OPENAI_MODEL", "gpt-4.1-mini"),
            **options,
        )


class Budget:
    def __init__(self, settings: Settings):
        self.requests = settings.max_requests
        self.output_tokens = settings.max_output_tokens
        self.requests_used = 0
        self.reserved_output_tokens = 0
        self.reported_output_tokens = 0

    def reserve(self, tokens: int) -> None:
        if self.requests < 1:
            raise EngineError("Provider request limit reached. Increase KNOWLEDGE_MAX_REQUESTS.")
        if self.output_tokens < tokens:
            raise EngineError("Output token limit reached. Increase KNOWLEDGE_MAX_OUTPUT_TOKENS.")
        self.requests -= 1
        self.output_tokens -= tokens
        self.requests_used += 1
        self.reserved_output_tokens += tokens

    def report_output(self, tokens: int) -> None:
        if tokens >= 0:
            self.reported_output_tokens += tokens
