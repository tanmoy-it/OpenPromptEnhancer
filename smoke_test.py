"""Live smoke test for OpenPromptEnhancer.

Examples:
    python smoke_test.py                 # fetch the provider's model list
    python smoke_test.py --chat          # also run one tiny completion

The API key is read from config.json or ${OPENCODE_API_KEY}; it is never
printed. No key is needed to fetch OpenCode's public model catalog.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

os.environ.setdefault("OPENPROMPTENHANCER_NO_PREFETCH", "1")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from OpenPromptEnhancer import DEFAULT_SYSTEM_PROMPT  # noqa: E402
from OpenPromptEnhancer.client import (  # noqa: E402
    chat_completion,
    fetch_models_cached,
)
from OpenPromptEnhancer.config import (  # noqa: E402
    get_active_provider,
    load_config,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", help="Path to a config.json override.")
    parser.add_argument(
        "--chat",
        action="store_true",
        help="Run one small chat completion after listing models.",
    )
    parser.add_argument("--model", help="Model ID to use with --chat.")
    parser.add_argument(
        "--prompt", default="a lighthouse at dusk", help="Prompt for --chat."
    )
    parser.add_argument(
        "--system",
        default=DEFAULT_SYSTEM_PROMPT,
        help="System prompt for --chat.",
    )
    args = parser.parse_args()

    if args.config:
        os.environ["OPENPROMPTENHANCER_CONFIG"] = args.config

    config = load_config()
    provider_name, provider = get_active_provider(config)
    config_file = Path(config["_path"])
    print(f"Provider: {provider_name} ({provider.get('label')})")
    print(f"Config:   {config_file}")
    print(f"Chat URL: {provider['base_url']}/chat/completions")
    print(f"Models:   {provider.get('models_url')}")

    models = fetch_models_cached(
        provider_name,
        provider,
        config_path_override=config_file,
        force=True,
    )
    print(f"\nFound {len(models)} chat models:")
    for model in models[:25]:
        print(f"  - {model['id']}")
    if len(models) > 25:
        print(f"  ... and {len(models) - 25} more")

    if not args.chat:
        return 0

    preferred = str(provider.get("default_model") or "").strip()
    available_ids = {model["id"] for model in models}
    model = args.model or (preferred if preferred in available_ids else models[0]["id"])
    print(f"\nCalling {model} ...")
    try:
        text = asyncio.run(
            chat_completion(
                provider_name=provider_name,
                provider=provider,
                model=model,
                system_prompt=args.system,
                prompt=args.prompt,
                temperature=0.7,
                max_tokens=128,
                config_path_override=config_file,
            )
        )
    except Exception as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1

    print("\nEnhanced prompt:")
    print(text[:1000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
