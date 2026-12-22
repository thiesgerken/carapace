import assert from "node:assert/strict";
import test from "node:test";

import { modelFamily } from "./model-family";

test("modelFamily goes by the last part of the provider's name", () => {
  const families = {
    "anthropic/claude-sonnet-4-6": "claude",
    "gemini/gemini-3.5-flash": "gemini",
    "google/gemma-4-26b-a4b": "gemma",
    "gpt-5.5": "gpt",
    "openai/gpt-oss-120b": "gpt",
    "o4-mini": "gpt",
    "ollama/qwen3": "qwen",
    "unsloth/Qwen3.6-27B": "qwen",
    "meta-llama/Llama-4-Scout": "llama",
    "mistral/ministral-8b": "mistral",
    "open-mixtral-8x7b": "mistral",
    "deepseek-r1-distill-llama-70b": "deepseek",
    "x-ai/grok-4": "grok",
    "acme/solo-3": null,
  };
  for (const [name, family] of Object.entries(families)) assert.equal(modelFamily(name), family, name);
});
