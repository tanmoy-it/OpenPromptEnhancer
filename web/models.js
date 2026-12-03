import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const NODE_CLASS = "OpenPromptEnhancer";
const MODELS_ROUTE = "/oprompten/models";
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

function setupNode(node) {
  if (node._openPromptEnhancerSetup) return;
  node._openPromptEnhancerSetup = true;

  const button = node.addWidget("button", "Refresh models", null, () => {
    refreshModels(node, true);
  });
  if (button) {
    // UI-only control: keep it out of workflows and API prompts.
    button.serialize = false;
    if (button.options) button.options.serialize = false;
  }

  // Populate the dropdown from the server cache only when the node has no
  // usable selection. Workflows that already have a model do not need a
  // request; the button below handles explicit refreshes.
  const widget = findModelWidget(node);
  const current = String(widget?.value ?? "");
  if (!current || current === PLACEHOLDER) {
    refreshModels(node, false);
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
