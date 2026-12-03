import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const NODE_CLASS = "OpenPromptEnhancer";
const MODELS_ROUTE = "/oprompten/models";
const SESSION_ROUTE = "/oprompten/session";
const SESSION_KEY_ROUTE = "/oprompten/session-key";
const PLACEHOLDER = "(no models - check config.json)";

function findModelWidget(node) {
  return node.widgets?.find((widget) => widget.name === "model");
}

function applyModels(widget, models, defaultModel) {
  if (!widget || !Array.isArray(models)) return;

  const ids = models
    .map((model) => (typeof model === "string" ? model : model?.id))
    .filter((id) => typeof id === "string" && id.length > 0);

  if (ids.length === 0) return;

  widget.options = widget.options || {};
  widget.options.values = ids;

  const current = String(widget.value ?? "");
  // Preserve a saved model that the provider no longer lists: the server's
  // VALIDATE_INPUTS accepts it, and overwriting it would silently change an
  // existing workflow. Only fill in an empty/placeholder selection.
  if (!current || current === PLACEHOLDER) {
    widget.value =
      typeof defaultModel === "string" && ids.includes(defaultModel)
        ? defaultModel
        : ids[0];
  }
}

async function refreshModels(node, force) {
  try {
    const response = await api.fetchApi(
      `${MODELS_ROUTE}?force=${force ? 1 : 0}`,
    );
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    const data = await response.json();
    if (data?.error) {
      console.warn("[OpenPromptEnhancer] model refresh:", data.error);
    }
    const widget = findModelWidget(node);
    applyModels(widget, data?.models || [], data?.default_model);
    if (widget && Array.isArray(data?.models) && data.models.length > 0) {
      node.setDirtyCanvas(true, true);
    }
  } catch (error) {
    console.warn("[OpenPromptEnhancer] could not refresh models:", error);
  }
}

function setSessionStatus(node, hasKey, provider, message) {
  const status = node._openPromptEnhancerStatusText;
  if (!status) return;

  if (message) {
    status.textContent = message;
  } else if (hasKey) {
    status.textContent = `Session key set${provider ? ` (${provider})` : ""}`;
  } else {
    status.textContent = "No session key (falls back to config/env)";
  }
  status.style.color = hasKey
    ? "var(--success, #6c6)"
    : "var(--muted-foreground, #999)";
}

function updateAllSessionStatuses(hasKey, provider) {
  const nodes = app.graph?._nodes || app.graph?.nodes || [];
  for (const node of nodes) {
    if (node?._openPromptEnhancerStatusText) {
      setSessionStatus(node, hasKey, provider);
    }
  }
}

async function refreshSession(node) {
  try {
    const response = await api.fetchApi(SESSION_ROUTE);
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    const data = await response.json();
    const hasKey = Boolean(data?.has_key);
    setSessionStatus(
      node,
      hasKey,
      data?.provider,
      data?.error ? `Session status: ${data.error}` : "",
    );
    return hasKey;
  } catch (error) {
    console.warn("[OpenPromptEnhancer] could not read session status:", error);
    setSessionStatus(node, false, "", "Session status unavailable");
    return false;
  }
}

function setupSessionKey(node) {
  if (node._openPromptEnhancerSessionSetup) return;
  node._openPromptEnhancerSessionSetup = true;

  const root = document.createElement("div");
  root.style.cssText =
    "display:flex;flex-direction:column;gap:3px;padding:2px;width:100%;box-sizing:border-box;";

  const row = document.createElement("div");
  row.style.cssText = "display:flex;gap:6px;align-items:center;width:100%;";

  const input = document.createElement("input");
  input.type = "password";
  input.placeholder = "API key (session only)";
  input.autocomplete = "off";
  input.spellcheck = false;
  input.title =
    "Stored in ComfyUI server memory only. Not saved to the workflow or disk. Cleared when ComfyUI restarts.";
  input.style.cssText =
    "flex:1;min-width:0;font-size:11px;padding:3px 6px;box-sizing:border-box;";

  const setButton = document.createElement("button");
  setButton.type = "button";
  setButton.textContent = "Set";
  setButton.style.cssText =
    "font-size:11px;padding:3px 8px;cursor:pointer;white-space:nowrap;";

  const clearButton = document.createElement("button");
  clearButton.type = "button";
  clearButton.textContent = "Clear";
  clearButton.style.cssText =
    "font-size:11px;padding:3px 8px;cursor:pointer;white-space:nowrap;";

  const status = document.createElement("div");
  status.textContent = "No session key (falls back to config/env)";
  status.style.cssText =
    "font-size:10px;line-height:1.2;opacity:0.85;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;";

  row.append(input, setButton, clearButton);
  root.append(row, status);
  node._openPromptEnhancerStatusText = status;

  const domWidget = node.addDOMWidget(
    "openprompt_session_key",
    "openprompt_session_key",
    root,
    {
      hideOnZoom: true,
      getMinHeight: () => 52,
      getHeight: () => 52,
      serialize: false,
    },
  );
  if (domWidget) {
    domWidget.serialize = false;
    if (domWidget.options) domWidget.options.serialize = false;
  }

  const setBusy = (busy) => {
    setButton.disabled = busy;
    clearButton.disabled = busy;
    input.disabled = busy;
  };

  const sendKey = async (key) => {
    const response = await api.fetchApi(SESSION_KEY_ROUTE, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ api_key: key }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || data?.error) {
      throw new Error(data?.error || `HTTP ${response.status}`);
    }
    return data;
  };

  const saveKey = async () => {
    const key = input.value.trim();
    if (!key) {
      setSessionStatus(node, false, "", "Enter a key or click Clear");
      return;
    }

    setBusy(true);
    setSessionStatus(node, false, "", "Setting session key...");
    try {
      const data = await sendKey(key);
      // Never leave the key sitting in the DOM.
      input.value = "";
      setSessionStatus(node, Boolean(data?.has_key), data?.provider);
      updateAllSessionStatuses(Boolean(data?.has_key), data?.provider);
      await refreshModels(node, true);
    } catch (error) {
      console.warn("[OpenPromptEnhancer] could not set session key:", error);
      setSessionStatus(node, false, "", `Could not set key: ${error.message}`);
    } finally {
      setBusy(false);
    }
  };

  const clearKey = async () => {
    setBusy(true);
    setSessionStatus(node, false, "", "Clearing session key...");
    try {
      const data = await sendKey("");
      input.value = "";
      setSessionStatus(node, false, data?.provider);
      updateAllSessionStatuses(false, data?.provider);
      await refreshModels(node, true);
    } catch (error) {
      console.warn("[OpenPromptEnhancer] could not clear session key:", error);
      setSessionStatus(node, true, "", `Could not clear key: ${error.message}`);
    } finally {
      setBusy(false);
    }
  };

  setButton.addEventListener("click", saveKey);
  clearButton.addEventListener("click", clearKey);
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      saveKey();
    }
  });

  refreshSession(node).then((hasKey) => {
    if (hasKey) {
      refreshModels(node, false);
      return;
    }
    const widget = findModelWidget(node);
    const current = String(widget?.value ?? "");
    if (!current || current === PLACEHOLDER) {
      refreshModels(node, false);
    }
  });
}

function setupNode(node) {
  if (node._openPromptEnhancerSetup) return;
  node._openPromptEnhancerSetup = true;

  setupSessionKey(node);

  const button = node.addWidget("button", "Refresh models", null, () => {
    refreshModels(node, true);
  });
  if (button) {
    // UI-only control: keep it out of workflows and API prompts.
    button.serialize = false;
    if (button.options) button.options.serialize = false;
  }
}

app.registerExtension({
  name: "OpenPromptEnhancer.Models",
  async beforeRegisterNodeDef(nodeType, nodeData) {
    if (nodeData?.name !== NODE_CLASS) return;

    const onNodeCreated = nodeType.prototype.onNodeCreated;
    nodeType.prototype.onNodeCreated = function () {
      const result = onNodeCreated?.apply(this, arguments);
      setupNode(this);
      return result;
    };
  },
});

