/** In this order: a distilled model carries its base in the name too, as in "deepseek-r1-distill-qwen". */
const FAMILIES = [
  ["deepseek", /deepseek/],
  ["claude", /claude/],
  ["gemini", /gemini/],
  ["gemma", /gemma/],
  ["qwen", /qwen|qwq/],
  ["mistral", /mi[sx]tral|(code|dev|mini|magi)stral|(pix|vox)tral/],
  ["grok", /grok/],
  ["gpt", /gpt|codex|^o\d/],
  ["llama", /llama/],
] as const;

export type ModelFamily = (typeof FAMILIES)[number][0];

/** Recognizes a model's family by the last part of its name: "ollama/qwen3" is no Llama. */
export function modelFamily(name: string): ModelFamily | null {
  const model = name.slice(name.lastIndexOf("/") + 1).toLowerCase();
  return FAMILIES.find(([, pattern]) => pattern.test(model))?.[0] ?? null;
}
