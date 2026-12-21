import assert from "node:assert/strict";
import test from "node:test";

import { flushReact, installDom, renderReact, runInAct } from "../../test/react-test-utils";

import { type ModelDraft, ModelRow, modelsFromDraft, sortModelDrafts } from "./admin-models-view";

function translate(key: string, values?: Record<string, string | number>): string {
  if (!values) return key;
  return Object.entries(values).reduce((message, [name, value]) => message.replaceAll(`{${name}}`, String(value)), key);
}

const anthropicRow: ModelDraft = {
  rowId: "model-1",
  provider: "anthropic",
  name: "claude-haiku-4-5",
  id: "",
  maxInputTokens: "",
  compactionThresholdTokens: "",
  thinking: "",
  thinkingBudgetTokens: "",
  baseUrl: "",
  vision: false,
  enabled: true,
  apiKeySource: "none",
  apiKeyValue: "",
  apiKeyConfigured: false,
  apiKeyConfiguredSource: "none",
};

function entryFromDraft(patch: Partial<ModelDraft>) {
  return modelsFromDraft([{ ...anthropicRow, ...patch }], translate)[0]!;
}

test("modelsFromDraft sends the compaction threshold, empty as null", () => {
  assert.equal(entryFromDraft({ maxInputTokens: "200000", compactionThresholdTokens: "90000" }).compaction_threshold_tokens, 90000);
  assert.equal(entryFromDraft({ maxInputTokens: "200000" }).compaction_threshold_tokens, null);
});

test("modelsFromDraft omits OpenAI-only fields for other providers", () => {
  const model = entryFromDraft({
    thinkingBudgetTokens: "128",
    baseUrl: "http://127.0.0.1:1234/v1",
    apiKeySource: "raw",
    apiKeyConfigured: true,
    apiKeyConfiguredSource: "raw",
  });

  assert.equal(model.provider, "anthropic");
  assert.equal(Object.hasOwn(model, "thinking_budget_tokens"), false);
  assert.equal(Object.hasOwn(model, "base_url"), false);
  assert.equal(Object.hasOwn(model, "api_key"), false);
});

test("modelsFromDraft reuses configured raw OpenAI secrets", () => {
  const model = entryFromDraft({
    provider: "openai",
    name: "gpt-4o-mini",
    id: "local:test",
    baseUrl: "http://127.0.0.1:1234/v1",
    apiKeySource: "raw",
    apiKeyConfigured: true,
    apiKeyConfiguredSource: "raw",
  });

  assert.deepEqual(model.api_key, { source: "raw" });
});

test("modelsFromDraft includes OpenRouter API key fields without base URL", () => {
  const model = entryFromDraft({
    provider: "openrouter",
    name: "anthropic/claude-sonnet-4.5",
    id: "openrouter:sonnet",
    thinkingBudgetTokens: "128",
    baseUrl: "https://openrouter.ai/api/v1",
    apiKeySource: "env",
    apiKeyValue: "OPENROUTER_API_KEY",
  });

  assert.equal(model.provider, "openrouter");
  assert.deepEqual(model.api_key, { source: "env", value: "OPENROUTER_API_KEY" });
  assert.equal(Object.hasOwn(model, "base_url"), false);
  assert.equal(Object.hasOwn(model, "thinking_budget_tokens"), false);
});

test("modelsFromDraft carries the vision flag", () => {
  assert.equal(entryFromDraft({ vision: true }).vision, true);
});

test("sortModelDrafts orders complete rows by provider then model name while keeping incomplete rows first", () => {
  const sorted = sortModelDrafts([
    {
      rowId: "model-1",
      provider: "openai",
      name: "gpt-4o-mini",
      id: "",
      maxInputTokens: "",
      compactionThresholdTokens: "",
      thinking: "",
      thinkingBudgetTokens: "",
      baseUrl: "",
      vision: false,
      enabled: true,
      apiKeySource: "none",
      apiKeyValue: "",
      apiKeyConfigured: false,
      apiKeyConfiguredSource: "none",
    },
    {
      rowId: "model-2",
      provider: "anthropic",
      name: "claude-sonnet-4-6",
      id: "",
      maxInputTokens: "",
      compactionThresholdTokens: "",
      thinking: "",
      thinkingBudgetTokens: "",
      baseUrl: "",
      vision: false,
      enabled: true,
      apiKeySource: "none",
      apiKeyValue: "",
      apiKeyConfigured: false,
      apiKeyConfiguredSource: "none",
    },
    {
      rowId: "model-3",
      provider: "openai",
      name: "",
      id: "",
      maxInputTokens: "",
      compactionThresholdTokens: "",
      thinking: "",
      thinkingBudgetTokens: "",
      baseUrl: "",
      vision: false,
      enabled: true,
      apiKeySource: "none",
      apiKeyValue: "",
      apiKeyConfigured: false,
      apiKeyConfiguredSource: "none",
    },
    {
      rowId: "model-4",
      provider: "anthropic",
      name: "claude-haiku-4-5",
      id: "",
      maxInputTokens: "",
      compactionThresholdTokens: "",
      thinking: "",
      thinkingBudgetTokens: "",
      baseUrl: "",
      vision: false,
      enabled: true,
      apiKeySource: "none",
      apiKeyValue: "",
      apiKeyConfigured: false,
      apiKeyConfiguredSource: "none",
    },
  ]);

  assert.deepEqual(
    sorted.map((model) => model.rowId),
    ["model-3", "model-4", "model-2", "model-1"],
  );
});

test("ModelRow reopens incomplete rows after a manual collapse", async () => {
  const cleanup = installDom();

  try {
    const view = await renderReact(
      <ModelRow
        model={{
          rowId: "model-1",
          provider: "openai",
          name: "",
          id: "",
          maxInputTokens: "",
          compactionThresholdTokens: "",
          thinking: "",
          thinkingBudgetTokens: "",
          baseUrl: "",
          vision: false,
          enabled: true,
          apiKeySource: "none",
          apiKeyValue: "",
          apiKeyConfigured: false,
          apiKeyConfiguredSource: "none",
        }}
        disabled={false}
        onChange={() => undefined}
        onRemove={() => undefined}
        onCopy={() => undefined}
        t={translate}
      />,
    );

    try {
      const details = view.container.querySelector("details");
      assert.ok(details instanceof HTMLElement);
      assert.equal((details as HTMLDetailsElement).open, true);

      await runInAct(() => {
        (details as HTMLDetailsElement).open = false;
        details.dispatchEvent(new window.Event("toggle", { bubbles: true }));
      });
      await flushReact();

      assert.equal((details as HTMLDetailsElement).open, true);
    } finally {
      await view.unmount();
    }
  } finally {
    cleanup();
  }
});
