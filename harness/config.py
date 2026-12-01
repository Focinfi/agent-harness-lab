"""Provider configuration and a tiny .env loader.

The harness supports any OpenAI-compatible endpoint, but ships with a DeepSeek
preset because that is the cheapest way to run a real agent loop in China.

Resolution order (first wins):

    CLI flag  >  environment variable  >  provider preset

Secrets are never printed. Run "python -m harness doctor" to see what was
resolved and where it came from.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PRESETS_FILE = ".env"


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Preset:
    base_url: str
    model: str
    api_key_env: str
    max_tokens: int = 4096
    timeout_s: float = 180.0
    price_in: float = 0.0  # USD per 1M input tokens (cache miss)
    price_out: float = 0.0  # USD per 1M output tokens
    price_cache_hit: float = 0.0  # USD per 1M cached input tokens


# Pricing below is a rough estimate for cost display only. Always confirm on the
# provider's pricing page; the harness never uses it for billing decisions.
# DeepSeek: https://api-docs.deepseek.com/quick_start/pricing (peak rates, 2026-12)
PRESETS: dict[str, Preset] = {
    "deepseek": Preset(
        base_url="https://api.deepseek.com",
        model="deepseek-flash",
        api_key_env="DEEPSEEK_API_KEY",
        max_tokens=8192,
        timeout_s=300.0,
        price_in=0.30,
        price_out=1.20,
        price_cache_hit=0.006,
    ),
    "openai": Preset(
        base_url="https://api.openai.com/v1",
        model="gpt-4o-mini",
        api_key_env="OPENAI_API_KEY",
        max_tokens=4096,
        timeout_s=180.0,
        price_in=0.15,
        price_out=0.60,
        price_cache_hit=0.075,
    ),
}


@dataclass
class ModelConfig:
    provider: str
    base_url: str
    model: str
    api_key: str
    max_tokens: int
    timeout_s: float
    price_in: float
    price_out: float
    price_cache_hit: float
    thinking: str = "auto"  # auto | enabled | disabled (DeepSeek only)

    @property
    def has_key(self) -> bool:
        return bool(self.api_key)

    def masked_key(self) -> str:
        if not self.api_key:
            return "(unset)"
        if len(self.api_key) <= 10:
            return "***"
        return f"{self.api_key[:4]}...{self.api_key[-4:]}"

    def describe(self) -> dict[str, object]:
        return {
            "provider": self.provider,
            "base_url": self.base_url,
            "model": self.model,
            "api_key": self.masked_key(),
            "api_key_set": self.has_key,
            "max_tokens": self.max_tokens,
            "timeout_s": self.timeout_s,
            "thinking": self.thinking,
            "price_in": self.price_in,
            "price_out": self.price_out,
            "price_cache_hit": self.price_cache_hit,
        }


def load_env_file(path: Path | str = PRESETS_FILE) -> int:
    """Load KEY=VALUE lines into os.environ without overriding existing vars.

    Deliberately tiny: no interpolation, no export evaluation, no quoting rules
    beyond stripping a pair of single or double quotes.
    """
    path = Path(path)
    if not path.is_file():
        return 0
    loaded = 0
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value
            loaded += 1
    return loaded


def _float_env(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc


def resolve_model_config(
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    require_key: bool = True,
) -> ModelConfig:
    provider = (provider or os.environ.get("HARNESS_PROVIDER") or "deepseek").strip().lower()
    preset = PRESETS.get(provider)

    if preset is None and not (base_url or os.environ.get("HARNESS_BASE_URL")):
        raise ConfigError(
            f"unknown provider {provider!r}; set HARNESS_BASE_URL for a custom OpenAI-compatible endpoint"
        )

    resolved_base = (
        base_url
        or os.environ.get("HARNESS_BASE_URL")
        or (preset.base_url if preset else "")
    ).rstrip("/")
    resolved_model = (
        model
        or os.environ.get("HARNESS_MODEL")
        or (preset.model if preset else "")
    )
    api_key_env = preset.api_key_env if preset else "HARNESS_API_KEY"
    api_key = os.environ.get("HARNESS_API_KEY") or os.environ.get(api_key_env, "")

    thinking = (os.environ.get("HARNESS_THINKING") or "auto").strip().lower()
    if thinking not in ("auto", "enabled", "disabled"):
        raise ConfigError("HARNESS_THINKING must be one of auto, enabled, disabled")

    config = ModelConfig(
        provider=provider,
        base_url=resolved_base,
        model=resolved_model,
        api_key=api_key,
        max_tokens=_int_env("HARNESS_MAX_TOKENS", preset.max_tokens if preset else 4096),
        timeout_s=_float_env("HARNESS_TIMEOUT", preset.timeout_s if preset else 180.0),
        price_in=_float_env("HARNESS_PRICE_IN", preset.price_in if preset else 0.0),
        price_out=_float_env("HARNESS_PRICE_OUT", preset.price_out if preset else 0.0),
        price_cache_hit=_float_env(
            "HARNESS_PRICE_CACHE_HIT", preset.price_cache_hit if preset else 0.0
        ),
        thinking=thinking,
    )

    if not config.model:
        raise ConfigError("no model configured; pass --model or set HARNESS_MODEL")
    if require_key and not config.has_key:
        raise ConfigError(
            f"API key not found. Set {api_key_env} (or HARNESS_API_KEY), "
            f"or put it in {Path.cwd() / PRESETS_FILE}. "
            "The offline demo does not need a key: python -m harness demo --yes"
        )
    return config
