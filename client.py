"""HTTP client for OpenAI-compatible model discovery and chat completions.

Only standard-library HTTP is used for model discovery. Chat completions use
aiohttp, which ships with ComfyUI; the async node path keeps the ComfyUI event
loop responsive during long generations.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

try:
    import aiohttp
except ImportError:  # pragma: no cover - ComfyUI always provides aiohttp
    aiohttp = None

from .config import (
    MODELS_CACHE_TTL_SECONDS,
    ConfigError,
    models_cache_path,
    redact_secret,
    require_provider,
    resolve_api_key,
    resolve_session_id,
    write_json_atomic,
)

log = logging.getLogger(__name__)

MAX_MODELS_BYTES = 8 * 1024 * 1024
MAX_ERROR_CHARS = 600

_NON_CHAT_TYPE_TOKENS = (
    "embed",
    "image",
    "audio",
    "speech",
    "tts",
    "transcri",
    "rerank",
    "moderation",
    "decision",
    "video",
)
_NON_CHAT_ID_HINTS = (
    "embedding",
    "embed-",
    "text-embedding",
    "whisper",
    "tts-",
    "dall-e",
    "gpt-image",
    "sora",
    "moderation",
)

_cache_lock = threading.Lock()
_memory_cache: dict[str, dict[str, Any]] = {}


class ApiError(RuntimeError):
    """An HTTP/API failure whose message is safe to show in ComfyUI."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def _host(url: str) -> str:
    try:
        return urlsplit(url).netloc or url
    except Exception:
        return url


def _error_message_from_body(body: str) -> str:
    body = (body or "").strip()
    if not body:
        return ""
    try:
        data = json.loads(body)
    except Exception:
        return body[:MAX_ERROR_CHARS]

    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("detail") or error.get("type")
            if message:
                return str(message)
        if isinstance(error, str):
            return error
        for key in ("message", "detail", "error_description"):
            if data.get(key):
                return str(data[key])
    return body[:MAX_ERROR_CHARS]


def _http_error(
    status: int, body: str, url: str, api_key: str
) -> ApiError:
    message = _error_message_from_body(body) or "request failed"
    message = redact_secret(message, api_key)[:MAX_ERROR_CHARS]
    text = f"HTTP {status} from {_host(url)}: {message}"
    hints = {
        401: "Check that the API key is set correctly.",
        403: (
            "The key may not have access to this endpoint or model. "
            "OpenCode free-tier models return 403 outside OpenCode."
        ),
        404: "Check the API base URL and model ID.",
        429: "Rate limit or usage limit reached.",
    }
    hint = hints.get(status)
    if hint:
        text += f" {hint}"
    return ApiError(text, status=status)


def _headers(
    provider: dict[str, Any],
    api_key: str,
    session_id: str = "",
    json_body: bool = False,
) -> dict[str, str]:
    headers = {
        "Accept": "application/json",
        "User-Agent": str(
            provider.get("user_agent") or "ComfyUI-OpenPromptEnhancer"
        ),
    }
    if json_body:
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    session_header = str(provider.get("session_header") or "").strip()
    if session_header and session_id:
        headers[session_header] = session_id

    for key, value in (provider.get("extra_headers") or {}).items():
        if isinstance(key, str) and isinstance(value, str) and key.strip():
            headers[key.strip()] = value
    return headers


def models_url_for(provider: dict[str, Any]) -> str:
    url = str(provider.get("models_url") or "").strip()
    if url:
        return url
    base = str(provider.get("base_url") or "").rstrip("/")
    return f"{base}/models" if base else ""


def _http_json_sync(
    url: str, headers: dict[str, str], timeout: float, api_key: str
) -> Any:
    try:
        request = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(MAX_MODELS_BYTES + 1)
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read(MAX_MODELS_BYTES).decode("utf-8", "replace")
        except Exception:
            pass
        raise _http_error(exc.code, body, url, api_key) from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        message = redact_secret(str(reason), api_key)[:MAX_ERROR_CHARS]
        raise ApiError(
            f"Could not reach {_host(url)}: {message or 'connection failed'}"
        ) from None

    if len(raw) > MAX_MODELS_BYTES:
        raise ApiError(
            f"The model list from {_host(url)} is larger than "
            f"{MAX_MODELS_BYTES // (1024 * 1024)} MB."
        )
    if not raw:
        raise ApiError(f"The provider returned an empty response from {_host(url)}.")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ApiError(
            f"The provider returned non-JSON data from {_host(url)}."
        ) from None


def fetch_models_sync(
    provider: dict[str, Any], api_key: str = "", session_id: str = ""
) -> Any:
    url = models_url_for(provider)
    if not url:
        raise ConfigError("No models_url or base_url is configured.")
    headers = _headers(provider, api_key, session_id)
    timeout = float(provider.get("models_timeout_seconds") or 15.0)
    return _http_json_sync(url, headers, timeout, api_key)


def _is_non_chat_type(model_type: str) -> bool:
    value = (model_type or "").strip().lower()
    if not value:
        return False
    return any(token in value for token in _NON_CHAT_TYPE_TOKENS)


def _looks_non_chat(model_id: str) -> bool:
    value = model_id.lower()
    return any(hint in value for hint in _NON_CHAT_ID_HINTS)


def parse_models(data: Any) -> list[dict[str, str]]:
    """Parse common model-list shapes into normalized chat model entries."""
    items: list[Any] | None = None
    if isinstance(data, dict):
        for key in ("data", "models", "result"):
            value = data.get(key)
            if isinstance(value, list):
                items = value
                break
    elif isinstance(data, list):
        items = data

    if items is None:
        raise ApiError(
            "The model-list response did not contain a 'data', 'models', or "
            "'result' array."
        )

    models: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, str):
            model_id = item.strip()
            name = model_id
            model_type = ""
        elif isinstance(item, dict):
            model_id = str(
                item.get("id") or item.get("name") or item.get("model") or ""
            ).strip()
            name = str(item.get("name") or item.get("display_name") or model_id).strip()
            model_type = str(
                item.get("type") or item.get("model_type") or item.get("object") or ""
            ).strip()
        else:
            continue

        if not model_id or model_id in seen:
            continue
        if _is_non_chat_type(model_type) or _looks_non_chat(model_id):
            continue

        seen.add(model_id)
        models.append(
            {"id": model_id, "name": name or model_id, "type": model_type}
        )

    models.sort(key=lambda item: item["id"].lower())
    return models


def _models_from_config(provider: dict[str, Any]) -> list[dict[str, str]]:
    configured = provider.get("models") or []
    if not configured:
        return []
    try:
        return parse_models({"data": configured})
    except ApiError:
        return []


def _effective_api_key(
    provider: dict[str, Any], api_key_override: str | None
) -> str:
    """Return the in-memory session key, or the config/environment key."""
    if api_key_override is not None:
        return str(api_key_override).strip()
    return resolve_api_key(provider, required=False)


def _cache_key(
    path: Path, provider_name: str, provider: dict[str, Any], api_key: str
) -> str:
    fingerprint = (
        hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
        if api_key
        else ""
    )
    return "|".join(
        (
            str(path),
            provider_name,
            str(provider.get("base_url") or ""),
            str(provider.get("models_url") or ""),
            fingerprint,
        )
    )


def _read_cache_file(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except Exception as exc:
        log.warning("Could not read model cache %s: %s", path, exc)
        return {}
    if not isinstance(data, dict):
        return {}
    entries = data.get("entries")
    return entries if isinstance(entries, dict) else {}


def _load_cache_entry(
    path: Path,
    provider_name: str,
    provider: dict[str, Any],
    api_key: str,
    memory_only: bool = False,
) -> dict[str, Any] | None:
    key = _cache_key(path, provider_name, provider, api_key)
    with _cache_lock:
        entry = _memory_cache.get(key)
        if entry is None and not memory_only:
            entry = _read_cache_file(path).get(key)
            if isinstance(entry, dict):
                _memory_cache[key] = entry
    if not isinstance(entry, dict):
        return None

    models = entry.get("models")
    if not isinstance(models, list) or not models:
        return None
    return entry


def _save_cache_entry(
    path: Path,
    key: str,
    entry: dict[str, Any],
    persist: bool = True,
) -> None:
    if not persist:
        with _cache_lock:
            _memory_cache[key] = entry
        return

    with _cache_lock:
        _memory_cache[key] = entry
        entries = _read_cache_file(path)
        entries[key] = entry
    try:
        write_json_atomic(path, {"entries": entries})
    except Exception as exc:
        log.warning("Could not save model cache %s: %s", path, exc)


def get_cached_models(
    provider_name: str,
    provider: dict[str, Any],
    config_path_override: str | Path | None = None,
    api_key_override: str | None = None,
) -> list[dict[str, str]]:
    """Return cached or configured models without making a network call."""
    path = models_cache_path(config_path_override)
    api_key = _effective_api_key(provider, api_key_override)
    ephemeral = api_key_override is not None
    entry = _load_cache_entry(
        path, provider_name, provider, api_key, memory_only=ephemeral
    )
    if entry is not None:
        return entry["models"]

    configured = _models_from_config(provider)
    if configured:
        return configured
    return []


def fetch_models_cached(
    provider_name: str,
    provider: dict[str, Any],
    config_path_override: str | Path | None = None,
    force: bool = False,
    api_key_override: str | None = None,
    persist: bool = True,
) -> list[dict[str, str]]:
    """Return the provider's chat models, using a 10-minute cache.

    Session-key requests are memory-only: an override key is never hashed into
    the on-disk model cache. Config/environment keys keep the disk cache.
    """
    path = models_cache_path(config_path_override)
    api_key = _effective_api_key(provider, api_key_override)
    # Any caller-supplied key is treated as ephemeral, even if persist was
    # accidentally left True.
    persistent = bool(persist and api_key_override is None)
    memory_only = not persistent
    session_id = resolve_session_id(
        provider_name, provider, config_path_override=config_path_override
    )
    entry = _load_cache_entry(
        path, provider_name, provider, api_key, memory_only=memory_only
    )

    now = time.time()
    fresh = bool(
        entry
        and now - float(entry.get("fetched_at") or 0)
        < MODELS_CACHE_TTL_SECONDS
    )
    if entry is not None and fresh and not force:
        return entry["models"]

    try:
        data = fetch_models_sync(provider, api_key, session_id)
        models = parse_models(data)
        if not models:
            raise ApiError(
                "The provider returned no chat models. Add IDs to the provider's "
                "'models' list in config.json or use model_override."
            )
        fingerprint = (
            hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
            if api_key
            else ""
        )
        key = _cache_key(path, provider_name, provider, api_key)
        entry = {
            "base_url": provider.get("base_url") or "",
            "models_url": provider.get("models_url") or "",
            "key_fingerprint": fingerprint,
            "fetched_at": now,
            "models": models,
        }
        _save_cache_entry(path, key, entry, persist=persistent)
        log.info(
            "Fetched %d chat models for provider %s", len(models), provider_name
        )
        return models
    except Exception as exc:
        if entry is not None:
            log.warning(
                "Model refresh failed for %s; using cached list (%d models): %s",
                provider_name,
                len(entry["models"]),
                exc,
            )
            return entry["models"]

        configured = _models_from_config(provider)
        if configured:
            log.warning(
                "Model refresh failed for %s; using configured models: %s",
                provider_name,
                exc,
            )
            return configured
        raise


def list_models_for_ui(
    config: dict[str, Any], api_key_override: str | None = None
) -> list[str]:
    """Model IDs for the ComfyUI combo. Never raises or makes a network call."""
    try:
        provider_name, provider = _active_from_config(config)
        models = get_cached_models(
            provider_name,
            provider,
            config_path_override=config.get("_path"),
            api_key_override=api_key_override,
        )
        return [item["id"] for item in models if item.get("id")]
    except Exception as exc:
        log.warning("Could not load models for the node UI: %s", exc)
        return []


def configured_or_cached_models(
    provider_name: str,
    provider: dict[str, Any],
    config_path_override: str | Path | None = None,
    api_key_override: str | None = None,
) -> list[dict[str, str]]:
    """Fallback list used by the refresh route after a failed fetch."""
    return get_cached_models(
        provider_name,
        provider,
        config_path_override,
        api_key_override=api_key_override,
    )


def _active_from_config(config: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    # Local import avoids a circular import at module load time.
    from .config import get_active_provider

    return get_active_provider(config)


def _build_messages(
    system_prompt: str, prompt: str, system_role: str
) -> list[dict[str, str]]:
    user_message = {"role": "user", "content": prompt}
    system_prompt = system_prompt.strip()
    if not system_prompt:
        return [user_message]
    if system_role == "merge":
        return [
            {
                "role": "user",
                "content": f"{system_prompt}\n\n{prompt}",
            }
        ]
    return [
        {"role": system_role, "content": system_prompt},
        user_message,
    ]


def _build_payload(
    model: str,
    messages: list[dict[str, str]],
    temperature: float | None,
    max_tokens: int | None,
    provider: dict[str, Any],
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": False,
    }
    if temperature is not None:
        payload["temperature"] = float(temperature)

    max_tokens_field = str(
        provider.get("max_tokens_field") or "max_tokens"
    )
    if max_tokens is not None and int(max_tokens) > 0 and max_tokens_field != "none":
        payload[max_tokens_field] = int(max_tokens)
    return payload


def _content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    if isinstance(content, dict):
        text = content.get("text")
        if isinstance(text, str):
            return text
    return ""


def _extract_text(data: Any) -> tuple[str, str | None]:
    if not isinstance(data, dict):
        raise ApiError("The provider returned an unexpected response shape.")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ApiError("The provider response did not contain any choices.")

    choice = choices[0] if isinstance(choices[0], dict) else {}
    message = choice.get("message")
    if not isinstance(message, dict):
        message = {}

    text = _content_to_text(message.get("content"))
    if not text.strip():
        text = _content_to_text(choice.get("text"))

    if not text.strip():
        if message.get("reasoning_content") or message.get("reasoning"):
            raise ApiError(
                "The model returned reasoning but no answer text. Try a "
                "non-reasoning model or raise max_tokens."
            )
        if choice.get("finish_reason") == "length":
            raise ApiError(
                "The model ran out of output tokens before returning text. "
                "Raise max_tokens."
            )
        raise ApiError("The provider returned an empty response.")

    return text.strip(), choice.get("finish_reason")


async def _post_chat(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    api_key: str,
    timeout_seconds: float,
) -> str:
    if aiohttp is None:
        raise ApiError(
            "aiohttp is not available. It is bundled with ComfyUI; install it "
            "to run this node outside ComfyUI."
        )

    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    try:
        async with aiohttp.ClientSession(
            timeout=timeout, trust_env=True
        ) as session:
            async with session.post(url, headers=headers, json=payload) as response:
                raw = await response.text()
                status = response.status
    except asyncio.TimeoutError:
        raise ApiError(
            f"Request to {_host(url)} timed out after {timeout_seconds:g}s."
        ) from None
    except (aiohttp.ClientError, OSError) as exc:
        message = redact_secret(str(exc), api_key)[:MAX_ERROR_CHARS]
        raise ApiError(
            f"Request to {_host(url)} failed: {message or 'connection failed'}"
        ) from None

    if status >= 400:
        raise _http_error(status, raw, url, api_key)

    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ApiError(
            f"The provider returned non-JSON data from {_host(url)}."
        ) from None

    text, finish_reason = _extract_text(data)
    if finish_reason == "length":
        log.warning(
            "The provider stopped at the output token limit; the enhanced "
            "prompt may be truncated."
        )
    return text


def _adjust_payload(
    payload: dict[str, Any],
    message: str,
    system_prompt: str,
    prompt: str,
    provider: dict[str, Any],
) -> dict[str, Any] | None:
    """Adjust one commonly rejected parameter after a 400 response."""
    lowered = message.lower()
    adjusted = copy.deepcopy(payload)
    changed = False

    if "max_tokens" in lowered and "max_tokens" in adjusted:
        adjusted["max_completion_tokens"] = adjusted.pop("max_tokens")
        changed = True

    if (
        "temperature" in lowered
        and "temperature" in adjusted
        and any(
            token in lowered
            for token in ("not support", "unsupported", "invalid", "only support")
        )
    ):
        adjusted.pop("temperature", None)
        changed = True

    if (
        system_prompt.strip()
        and provider.get("system_role") != "merge"
        and ("system" in lowered or "developer" in lowered)
        and any(
            token in lowered
            for token in (
                "not support",
                "unsupported",
                "invalid role",
                "unknown role",
                "only user",
            )
        )
    ):
        adjusted["messages"] = [
            {
                "role": "user",
                "content": f"{system_prompt.strip()}\n\n{prompt}",
            }
        ]
        changed = True

    return adjusted if changed else None


async def chat_completion(
    provider_name: str,
    provider: dict[str, Any],
    model: str,
    system_prompt: str,
    prompt: str,
    temperature: float | None = 0.7,
    max_tokens: int | None = 1024,
    config_path_override: str | Path | None = None,
    api_key_override: str | None = None,
) -> str:
    """Send one non-streaming chat completion and return the text."""
    base_url = str(provider.get("base_url") or "").strip().rstrip("/")
    if not base_url:
        raise ConfigError(
            f"Provider '{provider_name}' has no base_url. Set it in config.json."
        )
    require_provider(provider_name, provider)

    prompt = str(prompt or "")
    if not prompt.strip():
        raise ApiError("The prompt is empty.")

    api_key = _effective_api_key(provider, api_key_override)
    session_id = resolve_session_id(
        provider_name, provider, config_path_override=config_path_override
    )
    url = f"{base_url}/chat/completions"
    headers = _headers(provider, api_key, session_id, json_body=True)
    messages = _build_messages(
        str(system_prompt or ""),
        prompt,
        str(provider.get("system_role") or "system"),
    )
    payload = _build_payload(
        model=model,
        messages=messages,
        temperature=temperature,
        max_tokens=max_tokens,
        provider=provider,
    )
    timeout_seconds = float(provider.get("timeout_seconds") or 120.0)

    try:
        return await _post_chat(
            url, headers, payload, api_key, timeout_seconds
        )
    except ApiError as exc:
        if exc.status != 400:
            raise
        adjusted = _adjust_payload(
            payload,
            str(exc),
            str(system_prompt or ""),
            prompt,
            provider,
        )
        if adjusted is None:
            raise
        log.info(
            "Retrying %s/%s with adjusted request parameters",
            provider_name,
            model,
        )
        return await _post_chat(
            url, headers, adjusted, api_key, timeout_seconds
        )
