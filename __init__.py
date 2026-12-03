"""ComfyUI prompt enhancer for OpenAI-compatible APIs.

The node sends one system prompt and one user prompt to the active provider and
returns the enhanced text. API keys can be entered on the node for the current
session, kept in server memory only, or read from a server-side config file.
They never enter a workflow or an exported image.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from pathlib import Path

from .client import (
    ApiError,
    chat_completion,
    configured_or_cached_models,
    fetch_models_cached,
    list_models_for_ui,
)
from .config import (
    NO_PREFETCH_ENV,
    ConfigError,
    get_active_provider,
    load_config,
)
from .session_keys import (
    clear_session_key,
    get_session_key,
    set_session_key,
)
from .version import __version__

log = logging.getLogger("OpenPromptEnhancer")

NODE_CLASS = "OpenPromptEnhancer"
NODE_DISPLAY_NAME = "Prompt Enhancer (OpenAI Compatible)"
MODELS_ROUTE = "/oprompten/models"
SESSION_ROUTE = "/oprompten/session"
SESSION_KEY_ROUTE = "/oprompten/session-key"
NO_MODELS_PLACEHOLDER = "(no models - check config.json)"

DEFAULT_SYSTEM_PROMPT = (
    "You are an expert prompt engineer. Rewrite the user's prompt into one "
    "polished, self-contained prompt for an AI image-generation model.\n\n"
    "Keep the user's subject and intent. Add concrete visual details where they "
    "help: composition, lighting, materials, camera or lens, atmosphere, color "
    "palette, and style. Do not introduce contradictions. Do not explain your "
    "work, add labels, or wrap the result in quotation marks. Output only the "
    "enhanced prompt as a single paragraph."
)


def _model_options() -> tuple[list[str], str]:
    """Return (model IDs, default model) without blocking on the network."""
    try:
        config = load_config()
        provider_name, provider = get_active_provider(config)
        ephemeral = get_session_key(provider_name) or None
        models = list_models_for_ui(config, api_key_override=ephemeral)
        if not models:
            return [NO_MODELS_PLACEHOLDER], NO_MODELS_PLACEHOLDER
        preferred = str(provider.get("default_model") or "").strip()
        default = preferred if preferred in models else models[0]
        return models, default
    except Exception as exc:
        log.warning("Could not load config for the node UI: %s", exc)
        return [NO_MODELS_PLACEHOLDER], NO_MODELS_PLACEHOLDER


class PromptEnhancer:
    CATEGORY = "prompt"
    FUNCTION = "enhance"
    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("enhanced_prompt",)
    DESCRIPTION = (
        "Sends a system prompt and a user prompt to your active "
        "OpenAI-compatible provider, then returns the enhanced text. "
        "Models are fetched from the provider. Enter an API key on the node "
        "for the current ComfyUI session, or keep it in config.json or an "
        "environment variable."
    )

    @classmethod
    def INPUT_TYPES(cls) -> dict:
        ensure_routes()
        models, default_model = _model_options()
        return {
            "required": {
                "system_prompt": (
                    "STRING",
                    {
                        "multiline": True,
                        "default": DEFAULT_SYSTEM_PROMPT,
                        "dynamicPrompts": False,
                        "tooltip": (
                            "Master instructions sent to the model. Convert this "
                            "widget to an input if you want to drive it from "
                            "another node."
                        ),
                    },
                ),
                "prompt": (
                    "STRING",
                    {
                        "multiline": True,
                        "default": "",
                        "dynamicPrompts": False,
                        "tooltip": "The prompt text to enhance.",
                    },
                ),
                "model": (
                    models,
                    {
                        "default": default_model,
                        "tooltip": (
                            "Chat models fetched from the active provider. "
                            "Use the Refresh models button to update the list."
                        ),
                    },
                ),
                "temperature": (
                    "FLOAT",
                    {
                        "default": 0.7,
                        "min": 0.0,
                        "max": 2.0,
                        "step": 0.05,
                        "tooltip": "Sampling temperature for the enhancer.",
                    },
                ),
                "max_tokens": (
                    "INT",
                    {
                        "default": 1024,
                        "min": 0,
                        "max": 131072,
                        "step": 64,
                        "tooltip": (
                            "Maximum output tokens. 0 lets the provider use its "
                            "default."
                        ),
                    },
                ),
                "seed": (
                    "INT",
                    {
                        "default": 0,
                        "min": 0,
                        "max": 0xFFFFFFFFFFFFFFFF,
                        "control_after_generate": True,
                        "tooltip": (
                            "Cache buster only; not sent to the API. Set it to "
                            "randomize to force a fresh call, or keep it fixed to "
                            "reuse ComfyUI's cached result."
                        ),
                    },
                ),
            },
            "optional": {
                "model_override": (
                    "STRING",
                    {
                        "default": "",
                        "multiline": False,
                        "tooltip": (
                            "If set, this model ID is used instead of the "
                            "dropdown. Useful when a provider does not expose "
                            "/models."
                        ),
                    },
                ),
            },
        }

    @classmethod
    def VALIDATE_INPUTS(cls, model: str, model_override: str = "") -> bool | str:
        # Including model/model_override here makes ComfyUI skip its strict
        # combo-membership check, so a JS-refreshed list or a model_override
        # works even when the server's cached list is a little stale.
        if str(model_override or "").strip():
            return True
        if not str(model or "").strip():
            return "Select a model or enter a model_override."
        if model == NO_MODELS_PLACEHOLDER:
            return (
                "No models are available. Enter a session key on the node, "
                "set the API key in config.json, fix the provider URL, or use "
                "model_override."
            )
        return True

    async def enhance(
        self,
        system_prompt: str,
        prompt: str,
        model: str,
        temperature: float,
        max_tokens: int,
        seed: int,
        model_override: str = "",
    ):
        # seed is intentionally unused by the request: it is a ComfyUI cache
        # buster. Keeping it fixed reuses the cached result and avoids charges.
        del seed

        prompt = str(prompt or "")
        if not prompt.strip():
            raise RuntimeError("OpenPromptEnhancer: the prompt is empty.")

        selected_model = str(model_override or "").strip() or str(model or "").strip()
        if not selected_model or selected_model == NO_MODELS_PLACEHOLDER:
            raise RuntimeError(
                "OpenPromptEnhancer: no model selected. Choose one from the "
                "dropdown or set model_override."
            )

        try:
            config = load_config()
            provider_name, provider = get_active_provider(config)
            ephemeral = get_session_key(provider_name) or None
            enhanced = await chat_completion(
                provider_name=provider_name,
                provider=provider,
                model=selected_model,
                system_prompt=str(system_prompt or ""),
                prompt=prompt,
                temperature=float(temperature),
                max_tokens=int(max_tokens),
                config_path_override=Path(config["_path"]),
                api_key_override=ephemeral,
            )
        except (ConfigError, ApiError) as exc:
            raise RuntimeError(f"OpenPromptEnhancer: {exc}") from exc

        log.info(
            "Enhanced a prompt with %s / %s (%d characters)",
            provider_name,
            selected_model,
            len(enhanced),
        )
        return {"ui": {"text": [enhanced]}, "result": (enhanced,)}


# -- HTTP route for the frontend's Refresh models button --------------------


def _register_routes() -> bool:
    global _routes_registered
    if _routes_registered:
        return True

    with _route_lock:
        if _routes_registered:
            return True
        try:
            from server import PromptServer
        except Exception:
            return False

        instance = getattr(PromptServer, "instance", None)
        if instance is None:
            return False

        try:
            existing = {
                getattr(getattr(route, "resource", None), "canonical", "")
                for route in instance.routes.routes()
            }
        except Exception:
            existing = set()

        for method, path, handler in _route_table():
            if path in existing:
                continue
            try:
                getattr(instance.routes, method)(path)(handler)
            except Exception as exc:
                log.warning("Could not register %s %s: %s", method.upper(), path, exc)
                return False

        _routes_registered = True
        return True


def ensure_routes() -> bool:
    """Register the UI routes, retrying if called before server startup."""
    try:
        return _register_routes()
    except Exception as exc:
        log.warning("OpenPromptEnhancer route registration failed: %s", exc)
        return False


async def _models_handler(request):
    from aiohttp import web

    force = str(request.query.get("force", "0")).lower() in ("1", "true", "yes")
    provider_name = ""
    provider = None
    models: list[dict] = []
    error = ""

    try:
        config = load_config()
        provider_name, provider = get_active_provider(config)
        ephemeral = get_session_key(provider_name) or None
        models = await asyncio.to_thread(
            fetch_models_cached,
            provider_name,
            provider,
            config_path_override=Path(config["_path"]),
            force=force,
            api_key_override=ephemeral,
            persist=ephemeral is None,
        )
    except Exception as exc:
        error = str(exc)[:600]
        try:
            config = load_config()
            provider_name, provider = get_active_provider(config)
            ephemeral = get_session_key(provider_name) or None
            models = configured_or_cached_models(
                provider_name,
                provider,
                config_path_override=Path(config["_path"]),
                api_key_override=ephemeral,
            )
        except Exception:
            models = []

    model_ids = [
        item.get("id") for item in models if isinstance(item, dict) and item.get("id")
    ]
    preferred = str((provider or {}).get("default_model") or "").strip()
    default_model = preferred if preferred in model_ids else (model_ids[0] if model_ids else "")

    payload = {
        "provider": provider_name,
        "models": models,
        "default_model": default_model,
        "error": error or None,
    }
    return web.json_response(
        payload, headers={"Cache-Control": "no-store"}
    )


async def _session_handler(request):
    from aiohttp import web

    try:
        config = load_config()
        provider_name, _ = get_active_provider(config)
        return web.json_response(
            {
                "provider": provider_name,
                "has_key": bool(get_session_key(provider_name)),
            },
            headers={"Cache-Control": "no-store"},
        )
    except Exception as exc:
        return web.json_response(
            {
                "provider": "",
                "has_key": False,
                "error": str(exc)[:600],
            },
            headers={"Cache-Control": "no-store"},
        )


async def _session_key_handler(request):
    from aiohttp import web

    try:
        data = await request.json()
    except Exception:
        return web.json_response(
            {"error": "Invalid JSON body."},
            status=400,
            headers={"Cache-Control": "no-store"},
        )

    if not isinstance(data, dict):
        return web.json_response(
            {"error": "Expected a JSON object."},
            status=400,
            headers={"Cache-Control": "no-store"},
        )

    api_key = str(data.get("api_key") or "").strip()
    if len(api_key) > 8192 or "\n" in api_key or "\r" in api_key:
        return web.json_response(
            {"error": "Invalid API key format."},
            status=400,
            headers={"Cache-Control": "no-store"},
        )

    try:
        config = load_config()
        provider_name, _ = get_active_provider(config)
    except Exception as exc:
        return web.json_response(
            {"error": str(exc)[:600]},
            status=400,
            headers={"Cache-Control": "no-store"},
        )

    # An empty key clears the session entry. The key is never logged or echoed.
    if api_key:
        set_session_key(provider_name, api_key)
    else:
        clear_session_key(provider_name)
    return web.json_response(
        {
            "provider": provider_name,
            "has_key": bool(api_key),
        },
        headers={"Cache-Control": "no-store"},
    )


def _route_table() -> tuple[tuple[str, str, object], ...]:
    return (
        ("get", MODELS_ROUTE, _models_handler),
        ("get", SESSION_ROUTE, _session_handler),
        ("post", SESSION_KEY_ROUTE, _session_key_handler),
    )


_routes_registered = False
_route_lock = threading.Lock()
_prefetch_started = False
_prefetch_lock = threading.Lock()


def _prefetch_models() -> None:
    try:
        config = load_config()
        if not config.get("fetch_models_on_startup", True):
            return
        provider_name, provider = get_active_provider(config)
        fetch_models_cached(
            provider_name,
            provider,
            config_path_override=Path(config["_path"]),
        )
    except Exception as exc:
        log.warning("OpenPromptEnhancer model prefetch failed: %s", exc)


def _start_prefetch() -> None:
    global _prefetch_started
    if _prefetch_started:
        return
    with _prefetch_lock:
        if _prefetch_started:
            return
        _prefetch_started = True

    if os.environ.get(NO_PREFETCH_ENV):
        return

    thread = threading.Thread(
        target=_prefetch_models,
        name="OpenPromptEnhancer-prefetch",
        daemon=True,
    )
    thread.start()


NODE_CLASS_MAPPINGS = {NODE_CLASS: PromptEnhancer}
NODE_DISPLAY_NAME_MAPPINGS = {
    NODE_CLASS: NODE_DISPLAY_NAME,
}
WEB_DIRECTORY = "./web"

__all__ = [
    "NODE_CLASS_MAPPINGS",
    "NODE_DISPLAY_NAME_MAPPINGS",
    "WEB_DIRECTORY",
    "__version__",
]

ensure_routes()
_start_prefetch()
