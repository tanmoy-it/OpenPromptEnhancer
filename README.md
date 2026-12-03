# OpenPromptEnhancer

A ComfyUI custom node that enhances prompts with **any OpenAI-compatible API**. It fetches the provider's chat models, sends your system prompt plus the user prompt, and returns the enhanced text.

It ships with a first-class **OpenCode Go** preset, and the same node works with OpenAI, OpenRouter, OpenCode Console (pay-as-you-go), LM Studio, Ollama (OpenAI-compatible endpoint), and other compatible gateways.

```
system prompt + prompt + model  ->  /chat/completions  ->  enhanced prompt
```

## Features

- Model dropdown populated from the provider's `/v1/models`, with a **Refresh models** button.
- **Ephemeral session key field on the node**: paste a key, click Set, and it lives in ComfyUI's server memory only. It is excluded from the workflow, API prompt, config, and model cache, and it disappears when ComfyUI restarts.
- Optional persistent fallback via `config.json` or an environment variable; the session key takes precedence.
- One active provider at a time, selected in `config.json`; presets for OpenCode Go, OpenCode Console, OpenAI, OpenRouter, and a custom endpoint.
- System prompt and user prompt as multiline inputs; connect them from other nodes if you want.
- Async HTTP calls, so long generations do not freeze the ComfyUI server.
- Clear HTTP errors with the provider's message; the key is redacted.
- Optional `model_override` for providers that do not expose a model list.
- A `seed` input acts as a ComfyUI cache buster, so repeated queues can avoid duplicate API charges.
- No additional Python dependencies; ComfyUI already bundles `aiohttp`.

## Install

This is a normal custom node folder.

### Git clone

```bash
cd ComfyUI/custom_nodes
git clone https://github.com/tanmoy-it/OpenPromptEnhancer.git
```

Restart ComfyUI.

### Windows portable

Put the folder at:

```text
ComfyUI_windows_portable/ComfyUI/custom_nodes/OpenPromptEnhancer
```

You can copy it, or create a junction while developing:

```powershell
New-Item -ItemType Junction `
  -Path "C:\ComfyUI_windows_portable\ComfyUI\custom_nodes\OpenPromptEnhancer" `
  -Target "C:\dev\OpenPromptEnhancer"
```

## Configure the API key

On first start, the node creates `config.json` from `config.example.json`. The default active provider is **OpenCode Go**.

There are three ways to provide the key. The **session key field on the node** takes precedence while it is set.

### Option A: session key field on the node (ephemeral)

This is the recommended option for a local, single-user ComfyUI.

1. Add **Prompt Enhancer (OpenAI Compatible)**.
2. Paste your API key into the **API key (session only)** password field on the node.
3. Click **Set**. The status changes to `Session key set`.
4. The node refreshes the model list with that key.

How it behaves:

- The key is sent to your **local ComfyUI server** and kept only in its RAM.
- It is **not written** to `config.json`, `state.json`, `models_cache.json`, the workflow, the API prompt, or PNG metadata.
- The input field is cleared after Set, so the key does not stay in the DOM.
- It is **erased when ComfyUI restarts**, which is the "enter it again next time" behavior.
- Click **Clear** to remove it immediately.
- If you reload the browser without restarting ComfyUI, the server may still have the key; restart ComfyUI to force a fresh entry.
- On a shared ComfyUI server, the session key is server-wide while set. Use this mode only for a local, single-user instance.

Why is it not a normal ComfyUI input widget? Every normal widget value is serialized into the workflow and PNG metadata. This field is a small DOM control instead, deliberately excluded from serialization, and its value goes straight to the server's memory.

### Option B: environment variable (persistent fallback)

Set `OPENCODE_API_KEY` before launching ComfyUI. This is the best option for headless/API use or if you do not want to enter a key each time.

PowerShell, current session only:

```powershell
$env:OPENCODE_API_KEY = "oc_sk_your_key_here"
.\run_nvidia_gpu.bat
```

Persistent for the current Windows user:

```powershell
setx OPENCODE_API_KEY "oc_sk_your_key_here"
```

Close and reopen the terminal (or restart Windows) after `setx`, then start ComfyUI.

### Option C: put the key in `config.json`

Edit `config.json` and replace the placeholder:

```json
"api_key": "${OPENCODE_API_KEY}"
```

with your literal key:

```json
"api_key": "oc_sk_your_key_here"
```

`config.json` is ignored by Git. **Never put a key in a normal ComfyUI input widget**: ComfyUI serializes widget values into workflow JSON and PNG metadata. The node's dedicated session field is the exception because it is a non-serialized DOM control backed by server memory.

## Use

1. Add **Prompt Enhancer (OpenAI Compatible)** from the `prompt` category.
2. Paste your API key into the node's **API key (session only)** field and click **Set**. See [Option A](#option-a-session-key-field-on-the-node-ephemeral). If you use config/env instead, skip this.
3. Write your master instructions in `system_prompt`. The default is an image-prompt enhancer; replace it with your own instructions.
4. Put the text you want to improve in `prompt`.
5. Pick a model from the dropdown. The list comes from the active provider. Setting the key or clicking **Refresh models** updates it.
6. Queue the prompt. The enhanced text appears on the node and on the `enhanced_prompt` output.
7. Connect `enhanced_prompt` to a `CLIP Text Encode`, a text preview, or another node.

### `seed`

`seed` is a ComfyUI cache buster, not an API parameter. ComfyUI caches node outputs; if every input is identical, it reuses the previous result and does not call the API again.

- Set `seed` to **randomize** (the control under the number) if you want a fresh call on every queue.
- Keep it **fixed** to reuse the cached result and avoid charges.
- The seed is not sent to the provider; temperature provides variation.

## OpenCode Go

The `opencode-go` profile uses:

| Setting | Value |
| --- | --- |
| Chat base URL | `https://opencode.ai/inference/go/openai/v1` |
| Model list | `https://opencode.ai/inference/go/v1/models` |
| Auth | `Authorization: Bearer <key>` |
| Session header | `x-opencode-session: ses_...` |
| Default model | `deepseek-v4.1-flash` |

OpenCode Go asks clients to send a stable `x-opencode-session` value for text requests. This node generates one once and persists it in `state.json`; you do not need to manage it.

Use the **Go** base URL. If you switch to the pay-as-you-go Console endpoint, set:

```json
"active": "opencode-console"
```

The Console profile uses `https://opencode.ai/inference/openai/v1` and `https://opencode.ai/inference/v1/models`. The same OpenCode key works for both; the base URL decides which billing/entitlement applies.

Console free-tier chat models require the OpenCode client and return **403** when called from other clients. Paid Go models work through this node. OpenCode Go is intended for coding-agent-like traffic; review their terms for your use case.

## Other providers

Edit the `active` field and the matching provider in `config.json`:

```json
{
  "active": "openai",
  "providers": {
    "openai": {
      "base_url": "https://api.openai.com/v1",
      "models_url": "https://api.openai.com/v1/models",
      "api_key": "${OPENAI_API_KEY}"
    }
  }
}
```

For a local OpenAI-compatible server:

```json
{
  "active": "custom",
  "providers": {
    "custom": {
      "base_url": "http://127.0.0.1:1234/v1",
      "models_url": "",
      "api_key": "",
      "models": []
    }
  }
}
```

An empty `models_url` means `base_url + "/models"`. If the provider uses a different model endpoint, set `models_url` explicitly (for example Ollama's `http://127.0.0.1:11434/api/tags`).

Restart ComfyUI after changing `active`, or use **Refresh models** if only the key/model list changed.

## Configuration reference

Top level:

| Key | Default | Meaning |
| --- | --- | --- |
| `active` | `opencode-go` | Provider profile to use. |
| `fetch_models_on_startup` | `true` | Fetch the model list in a background thread when ComfyUI starts. |

Each entry under `providers`:

| Key | Default | Meaning |
| --- | --- | --- |
| `label` | provider name | Display label used in logs and the smoke test. |
| `base_url` | required | API root, usually ending in `/v1`. A full `/chat/completions` or `/models` URL is also accepted and normalized. |
| `models_url` | `base_url + "/models"` | Model-list endpoint. Set explicitly for nonstandard providers. |
| `api_key` | `""` | Literal key or `${ENV_VAR}`. Empty means no Authorization header (useful for local servers). |
| `models` | `[]` | Fallback model IDs when `/models` is unavailable. |
| `default_model` | `""` | Preferred initial model. Falls back to the first fetched model. |
| `timeout_seconds` | `120` | Total chat request timeout. |
| `models_timeout_seconds` | `15` | Model-list request timeout. |
| `user_agent` | `ComfyUI-OpenPromptEnhancer/0.2.0` | Custom User-Agent. |
| `extra_headers` | `{}` | Extra HTTP headers, if a gateway requires them. |
| `session_header` | `""` | Header name for session routing (OpenCode Go uses `x-opencode-session`). |
| `session_id` | `""` | Explicit session value, or `auto` to generate and persist one. |
| `system_role` | `system` | `system`, `developer`, or `merge` (put instructions in the user message). |
| `max_tokens_field` | `max_tokens` | `max_tokens`, `max_completion_tokens`, or `none`. |

Environment placeholders use `${NAME}`. A missing variable produces a clear warning and no Authorization header; the provider will usually answer with 401.

A session key entered on the node overrides the provider's `api_key` for the lifetime of the ComfyUI process. If no session key is set, the config/environment key is used.

## Security

- A **session key** is held in ComfyUI server RAM only. It is not written to `config.json`, `state.json`, `models_cache.json`, workflows, API prompts, or PNG metadata, and it disappears when ComfyUI restarts.
- The session key is sent from your browser to your **local ComfyUI server**; the server stores it in memory. If ComfyUI is exposed beyond localhost, use HTTPS and a trusted network.
- The session key is server-wide while set. Use it only on a local, single-user ComfyUI.
- Config/environment keys are read **on the server** and are never returned to the browser. The node's routes return model metadata and session status only, never the key or headers.
- `config.json`, `state.json`, and `models_cache.json` are in `.gitignore`.
- `config.json` is plaintext. Restrict its permissions if other users share the machine.
- Prompts and outputs are part of ComfyUI's workflow/history, like any text node. Do not put secrets in them.
- If you share a workflow, the API key stays behind; the recipient needs their own session key or `config.json`.

## Troubleshooting

**The model dropdown says `(no models - check config.json)`**

- Enter the key in the node's **API key (session only)** field and click **Set**, or set the config/environment key.
- Click **Refresh models**.
- Set a fallback in `providers.<name>.models`, or type a model ID into `model_override`.
- Confirm `base_url` ends at the API root (usually `/v1`).

**401 Unauthorized**

- No key is available, or the key is expired or wrong.
- Enter the key in the node's session field and click **Set**, or set `OPENCODE_API_KEY` / `config.json`.
- The node status line shows whether a session key is active; it does not display the key.
- If using `${OPENCODE_API_KEY}`, make sure ComfyUI was launched from an environment where that variable exists.

**403 Forbidden**

- The key lacks access to the endpoint/model, or the OpenCode plan does not cover it.
- Console free-tier models return 403 outside OpenCode; use a paid/Go model.

**404 Not Found**

- `base_url` is wrong. For OpenAI it is `https://api.openai.com/v1`; for OpenCode Go it is `https://opencode.ai/inference/go/openai/v1`.
- The model ID may have been removed; refresh the list.

**429 / usage limit**

- The provider's rate limit or Go monthly/5-hour limit is reached. Wait, switch models, or check your console.

**The request times out**

- Raise `timeout_seconds` in the provider config.
- Long reasoning models may need more time or a higher `max_tokens`.

**Proxy**

- Chat requests use `trust_env=True`, so `HTTP_PROXY` / `HTTPS_PROXY` environment variables are respected.

**400 about `system` or `max_tokens`**

- The node retries once with a merged user message, `max_completion_tokens`, or without `temperature` when the provider's error clearly asks for it. You can also set `system_role` / `max_tokens_field` explicitly.

## Development

Run the unit tests with the ComfyUI Python (or any Python 3.10+ with `aiohttp`):

```powershell
cd OpenPromptEnhancer
$env:OPENPROMPTENHANCER_NO_PREFETCH = "1"
python -m unittest discover -s tests -t .
```

The suite uses a local mock OpenAI server; it does not call a real provider and needs no key. It covers model filtering, disk/memory cache behavior, session-key precedence, auth headers, session headers, parameter fallbacks, node validation, and output shape.

Live model-list check (no key required for OpenCode's public catalog):

```powershell
python smoke_test.py
```

Live chat check (uses your configured key):

```powershell
python smoke_test.py --chat
```

## Limitations

- Chat Completions only. Providers/models that exclusively use the OpenAI Responses API, Anthropic Messages, or Gemini's native API are not supported directly. OpenCode Console translates its text models to Chat Completions, so its catalog works.
- Responses are not streamed; the node waits for the final text.
- One active provider at a time. Change `active` in `config.json` to switch; no node dropdown for profiles yet.
- The session key field is server-wide while ComfyUI is running and is intended for a local, single-user setup. Headless/API workflows should use the environment or config key.
- No automatic retries after a timeout or ambiguous failure, to avoid duplicate charges. One retry is made for clearly rejected parameters (system role, `max_tokens`, temperature).
- Model-list quality depends on the provider. Use `models`, `models_url`, or `model_override` when `/models` is missing or noisy.
- Prompt text is sent to your chosen provider; check that provider's privacy and training terms.
