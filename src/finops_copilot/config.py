"""Settings from environment variables and an optional .env file, and the app factory.

The model is chosen with FINOPS_MODEL as "provider:model":
  anthropic:claude-sonnet-5-5   (needs ANTHROPIC_API_KEY)  - the default
  openai:<model name>           (needs OPENAI_API_KEY)
Without a usable key the copilot runs with the offline rule-based planner.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .copilot import Copilot
from .planning import Composer, Planner, RulePlanner, TemplateComposer
from .store import Store

DEFAULT_MODEL = "anthropic:claude-sonnet-5-5"
KEY_VARS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}
KEY_PREFIX = {"anthropic": "sk-ant-", "openai": "sk-"}


def load_dotenv(path: Path = Path(".env")) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        os.environ.setdefault(k.strip(), v)


@dataclass(frozen=True)
class Settings:
    db_path: str = "data/finops.duckdb"
    model: str = DEFAULT_MODEL
    api_key: str | None = None
    offline: bool = False

    @property
    def provider(self) -> str:
        return self.model.split(":", 1)[0] if ":" in self.model else "anthropic"

    @property
    def model_name(self) -> str:
        return self.model.split(":", 1)[1] if ":" in self.model else self.model

    @property
    def llm_enabled(self) -> bool:
        return not self.offline and self.api_key is not None

    @classmethod
    def from_env(cls, offline: bool | None = None) -> Settings:
        load_dotenv()
        model = (os.environ.get("FINOPS_MODEL") or DEFAULT_MODEL).strip()
        provider = model.split(":", 1)[0] if ":" in model else "anthropic"
        if provider not in KEY_VARS:
            raise ValueError(f"FINOPS_MODEL provider must be one of {sorted(KEY_VARS)}, got {provider!r}")
        key = (os.environ.get(KEY_VARS[provider]) or "").strip() or None
        if key and not key.startswith(KEY_PREFIX[provider]):
            key = None  # placeholder text, not a key
        off = (
            offline
            if offline is not None
            else os.environ.get("FINOPS_OFFLINE", "").lower() in ("1", "true", "yes")
        )
        return cls(
            db_path=os.environ.get("FINOPS_DB", "data/finops.duckdb"),
            model=model,
            api_key=key,
            offline=off,
        )


def build_copilot(settings: Settings, store: Store | None = None) -> Copilot:
    store = store or Store(settings.db_path)
    planner: Planner
    composer: Composer
    if settings.llm_enabled and settings.api_key:
        from .llm import LLMComposer, LLMPlanner, make_model

        model = make_model(settings.provider, settings.api_key, settings.model_name)
        planner = LLMPlanner(model, settings.model)
        composer = LLMComposer(model, settings.model)
    else:
        planner, composer = RulePlanner(store), TemplateComposer()
    return Copilot(store, planner, composer)
