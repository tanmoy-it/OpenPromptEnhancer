"""Configuration and credential handling for OpenPromptEnhancer.

API keys are read on the ComfyUI server only. They are never sent to the
frontend and never written into workflow files.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .version import __version__

log = logging.getLogger(__name__)

NODE_DIR = Path(__file__).resolve().parent
CONFIG_ENV = "OPENPROMPTENHANCER_CONFIG"
NO_PREFETCH_ENV = "OPENPROMPTENHANCER_NO_PREFETCH"
DEFAULT_USER_AGENT = f"ComfyUI-OpenPromptEnhancer/{__version__}"
DEFAULT_TIMEOUT_SECONDS = 120.0
DEFAULT_MODELS_TIMEOUT_SECONDS = 15.0
MODELS_CACHE_TTL_SECONDS = 600

_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

DEFAULT_PROVIDERS: dict[str, dict[str, Any]] = {
    "opencode-go": {
        "label": "OpenCode Go",
        "base_url": "https://opencode.ai/inference/go/openai/v1",
        "models_url": "https://opencode.ai/inference/go/v1/models",
        "api_key": "${OPENCODE_API_KEY}",
        "session_header": "x-opencode-session",
        "session_id": "auto",
        "default_model": "deepseek-v4.1-flash",
    },
    "opencode-console": {
        "label": "OpenCode Console (pay-as-you-go)",
        "base_url": "https://opencode.ai/inference/openai/v1",
        "models_url": "https://opencode.ai/inference/v1/models",
        "api_key": "${OPENCODE_API_KEY}",
    },
    "openai": {
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "models_url": "https://api.openai.com/v1/models",
        "api_key": "${OPENAI_API_KEY}",
    },
    "openrouter": {
        "label": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "models_url": "https://openrouter.ai/api/v1/models",
        "api_key": "${OPENROUTER_API_KEY}",
    },
    "custom": {
        "label": "Custom OpenAI-compatible",
        "base_url": "http://127.0.0.1:1234/v1",
        "models_url": "",
        "api_key": "",
        "models": [],
    },
}

DEFAULT_CONFIG: dict[str, Any] = {
    "active": "opencode-go",
    "fetch_models_on_startup": True,
    "providers": DEFAULT_PROVIDERS,
}

DEFAULTS: dict[str, Any] = {
    "label": "",
    "base_url": "",
    "models_url": "",
    "api_key": "",
    "models": [],
    "default_model": "",
    "timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
    "models_timeout_seconds": DEFAULT_MODELS_TIMEOUT_SECONDS,
    "user_agent": DEFAULT_USER_AGENT,
    "extra_headers": {},
    "session_header": "",
    "session_id": "",
    "system_role": "system",
    "max_tokens_field": "max_tokens",
}


class ConfigError(RuntimeError):
    """A configuration error whose message is safe to show in the ComfyUI UI."""


def config_path() -> Path:
    """Return the active config path (environment override or node folder)."""
    override = os.environ.get(CONFIG_ENV, "").strip()
    if override:
        return Path(os.path.expanduser(override)).resolve()
    return (NODE_DIR / "config.json").resolve()


def _config_locations(path: str | os.PathLike[str] | None = None) -> tuple[Path, Path]:
    """Return (config path, directory for state/cache files)."""
    if path is None:
        cfg = config_path()
    else:
        cfg = Path(path).expanduser().resolve()
    return cfg, cfg.parent


def state_path(path: str | os.PathLike[str] | None = None) -> Path:
    return _config_locations(path)[1] / "state.json"


def models_cache_path(path: str | os.PathLike[str] | None = None) -> Path:
    return _config_locations(path)[1] / "models_cache.json"


def _expand_env(value: Any) -> Any:
    """Expand ${VAR} placeholders recursively, leaving unknown variables intact."""
    if isinstance(value, str):
        return _ENV_RE.sub(lambda match: os.environ.get(match.group(1), match.group(0)), value)
    if isinstance(value, list):
        return [_expand_env(item) for item in value]
    if isinstance(value, dict):
        return {key: _expand_env(item) for key, item in value.items()}
    return value


def normalize_base_url(value: str) -> str:
    """Normalize a chat-completions base URL.

    Accepts a base URL, or the full chat/models endpoint, and removes the
    endpoint suffix so callers always append /chat/completions themselves.
    """
    value = (value or "").strip().rstrip("/")
    for suffix in ("/chat/completions", "/models"):
        if value.endswith(suffix):
            value = value[: -len(suffix)].rstrip("/")
            break
    return value


def normalize_models_url(value: str, base_url: str) -> str:
    """Normalize the model-list URL.

    An explicit models_url is respected because some providers use a custom
    endpoint (for example Ollama's /api/tags). If it points at a /v1 base,
    /models is appended; if omitted, base_url + /models is used.
    """
    value = (value or "").strip().rstrip("/")
    if not value:
        return f"{base_url.rstrip('/')}/models" if base_url else ""
    if value.endswith("/chat/completions"):
        value = value[: -len("/chat/completions")].rstrip("/")
        return f"{value}/models" if value else ""
    if value.endswith("/v1"):
        return f"{value}/models"
    return value


def _positive_number(value: Any, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in ("0", "false", "no", "off")
    if value is None:
        return default
    return bool(value)


def _merge_provider(name: str, raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ConfigError(f"Provider '{name}' must be a JSON object.")

    provider = dict(DEFAULTS)
    provider.update(raw)

    provider["label"] = str(provider.get("label") or name).strip() or name
    provider["base_url"] = normalize_base_url(str(provider.get("base_url") or ""))
    provider["models_url"] = normalize_models_url(
        str(provider.get("models_url") or ""), provider["base_url"]
    )
    provider["api_key"] = str(provider.get("api_key") or "").strip()
    provider["default_model"] = str(provider.get("default_model") or "").strip()

    models = provider.get("models")
    if models is None:
        models = []
    if not isinstance(models, list):
        raise ConfigError(f"Provider '{name}' has a non-list 'models' value.")
    provider["models"] = [
        item for item in models if isinstance(item, (str, dict))
    ]

    extra_headers = provider.get("extra_headers")
    if extra_headers is None:
        extra_headers = {}
    if not isinstance(extra_headers, dict):
        raise ConfigError(f"Provider '{name}' has a non-object 'extra_headers' value.")
    provider["extra_headers"] = {
        str(key): str(value)
        for key, value in extra_headers.items()
        if str(key).strip()
    }

    provider["timeout_seconds"] = _positive_number(
        provider.get("timeout_seconds"), DEFAULT_TIMEOUT_SECONDS
    )
    provider["models_timeout_seconds"] = _positive_number(
        provider.get("models_timeout_seconds"), DEFAULT_MODELS_TIMEOUT_SECONDS
    )
    provider["user_agent"] = (
        str(provider.get("user_agent") or DEFAULT_USER_AGENT).strip()
        or DEFAULT_USER_AGENT
    )
    provider["session_header"] = str(provider.get("session_header") or "").strip()
    provider["session_id"] = str(provider.get("session_id") or "").strip()

    system_role = str(provider.get("system_role") or "system").strip().lower()
    if system_role not in ("system", "developer", "merge"):
        raise ConfigError(
            f"Provider '{name}' has system_role={system_role!r}; use "
            "'system', 'developer', or 'merge'."
        )
    provider["system_role"] = system_role

    max_tokens_field = str(provider.get("max_tokens_field") or "max_tokens").strip()
    if max_tokens_field not in ("max_tokens", "max_completion_tokens", "none"):
        raise ConfigError(
            f"Provider '{name}' has max_tokens_field={max_tokens_field!r}; use "
            "'max_tokens', 'max_completion_tokens', or 'none'."
        )
    provider["max_tokens_field"] = max_tokens_field

    return provider


def _default_config_data() -> dict[str, Any]:
    example = NODE_DIR / "config.example.json"
    if example.is_file():
        try:
            data = json.loads(example.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("providers"), dict):
                return data
        except Exception as exc:
            log.warning("Could not read %s: %s", example, exc)
    return json.loads(json.dumps(DEFAULT_CONFIG))


def _create_default_config(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(path, _default_config_data())
    log.info("OpenPromptEnhancer created a default config at %s", path)


def load_config(
    path: str | os.PathLike[str] | None = None, create: bool = True
) -> dict[str, Any]:
    """Load, expand, and validate a config file.

    Environment placeholders such as ${OPENCODE_API_KEY} are expanded. Unknown
    placeholders are left in place so resolve_api_key can report them clearly.
    """
    cfg_path, _ = _config_locations(path)
    if not cfg_path.exists():
        if not create:
            raise ConfigError(f"Config file not found: {cfg_path}")
        _create_default_config(cfg_path)

    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"Could not read {cfg_path}: {exc}") from None
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{cfg_path} is not valid JSON: {exc}") from None

    raw = _expand_env(raw)
    if not isinstance(raw, dict):
        raise ConfigError(f"{cfg_path} must contain a JSON object.")

    # Allow a single-provider config for convenience.
    if "providers" not in raw and "base_url" in raw:
        provider = {
            key: value
            for key, value in raw.items()
            if key not in ("active", "fetch_models_on_startup")
        }
        raw = {
            "active": "default",
            "fetch_models_on_startup": raw.get("fetch_models_on_startup", True),
            "providers": {"default": provider},
        }

    providers_raw = raw.get("providers")
    if not isinstance(providers_raw, dict) or not providers_raw:
        raise ConfigError(f"{cfg_path} must define a non-empty 'providers' object.")

    providers: dict[str, dict[str, Any]] = {}
    for name, value in providers_raw.items():
        providers[str(name)] = _merge_provider(str(name), value)

    active = str(raw.get("active") or next(iter(providers))).strip()
    if active not in providers:
        available = ", ".join(sorted(providers))
        raise ConfigError(
            f"Active provider '{active}' is not defined. Available: {available}."
        )

    return {
        "active": active,
        "fetch_models_on_startup": _as_bool(
            raw.get("fetch_models_on_startup"), True
        ),
        "providers": providers,
        "_path": str(cfg_path),
    }


def require_provider(name: str, provider: dict[str, Any]) -> dict[str, Any]:
    """Validate the parts of a provider needed for an HTTP call."""
    base_url = str(provider.get("base_url") or "").strip()
    if not base_url:
        raise ConfigError(
            f"Provider '{name}' has no base_url. Set it in config.json."
        )
    parsed = urlsplit(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ConfigError(
            f"Provider '{name}' has an invalid base_url: {base_url!r}. "
            "Use an http:// or https:// URL."
        )

    models_url = str(provider.get("models_url") or "").strip()
    if models_url:
        parsed_models = urlsplit(models_url)
        if parsed_models.scheme not in ("http", "https") or not parsed_models.netloc:
            raise ConfigError(
                f"Provider '{name}' has an invalid models_url: {models_url!r}."
            )
    return provider


def get_active_provider(
    config: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    providers = config.get("providers") or {}
    if not isinstance(providers, dict) or not providers:
        raise ConfigError("No providers are configured.")

    name = str(config.get("active") or "").strip()
    if not name:
        name = next(iter(providers))
    if name not in providers:
        available = ", ".join(sorted(providers))
        raise ConfigError(
            f"Active provider '{name}' is not defined. Available: {available}."
        )

    provider = providers[name]
    require_provider(name, provider)
    return name, provider


def resolve_api_key(
    provider: dict[str, Any], required: bool = False, warn: bool = True
) -> str:
    """Return the expanded API key, or report an unresolved ${VAR} clearly."""
    raw = str(provider.get("api_key") or "").strip()
    if not raw:
        if required:
            raise ConfigError(
                "No API key configured. Set api_key in config.json or use "
                "${ENV_VAR}."
            )
        return ""

    missing = sorted(
        {
            match.group(1)
            for match in _ENV_RE.finditer(raw)
            if not os.environ.get(match.group(1))
        }
    )
    if missing:
        message = (
            "API key environment variable(s) not set: "
            + ", ".join(missing)
            + ". Set the variable and restart ComfyUI, or put the key directly "
            "in config.json."
        )
        if required:
            raise ConfigError(message)
        if warn:
            log.warning("%s", message)
        return ""

    key = _ENV_RE.sub(
        lambda match: os.environ.get(match.group(1), ""), raw
    ).strip()
    if not key and required:
        raise ConfigError("The configured API key is empty.")
    return key


def load_state(path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    state_file = state_path(path)
    try:
        if not state_file.exists():
            return {}
        data = json.loads(state_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        log.warning("Could not read %s: %s", state_file, exc)
        return {}


def resolve_session_id(
    provider_name: str,
    provider: dict[str, Any],
    config_path_override: str | os.PathLike[str] | None = None,
) -> str:
    """Return the provider's session header value, creating a stable one.

    OpenCode Go asks clients to send a stable x-opencode-session value. When
    session_id is "auto", the value is generated once and kept in state.json.
    """
    header = str(provider.get("session_header") or "").strip()
    if not header:
        return ""

    session_id = str(provider.get("session_id") or "").strip()
    if session_id and session_id.lower() != "auto":
        return session_id

    state_file = state_path(config_path_override)
    state = load_state(config_path_override)
    sessions = state.get("sessions")
    if not isinstance(sessions, dict):
        sessions = {}
        state["sessions"] = sessions

    session_id = str(sessions.get(provider_name) or "").strip()
    if not session_id:
        session_id = "ses_" + uuid.uuid4().hex
        sessions[provider_name] = session_id
        try:
            write_json_atomic(state_file, state)
        except Exception as exc:
            log.warning("Could not save session ID to %s: %s", state_file, exc)
    return session_id


def write_json_atomic(path: str | os.PathLike[str], data: Any) -> None:
    """Write JSON atomically so a crash cannot leave a half-written file."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def redact_secret(text: Any, secret: str) -> str:
    """Remove a secret from an error/log string."""
    value = str(text)
    if secret:
        value = value.replace(secret, "[redacted]")
    return value
