"use client";

import { useTranslations } from "next-intl";
import { useCallback, useState } from "react";

import {
  getPlatformDefaults,
  getPlatformCatalog,
  updatePlatformDefaults,
  type AvailableModelInfo,
  type PlatformDefaultModelsSettings,
  type PlatformDefaultsInfo,
} from "@/lib/api";
import type { SessionBudgetSettings } from "@/lib/types";
import { withSelectedModelOption } from "@/components/model-picker";
import { numericLimit, PlatformForm, Section, TextInput, usePlatformForm, type Translate } from "@/components/platform-form";
import { RoleModelRow, RoleModelRows } from "@/components/role-model-row";

type Role = keyof PlatformDefaultModelsSettings;

export interface DefaultsDraft {
  defaultModels: Record<Role, string>;
  budget: Record<keyof Required<SessionBudgetSettings>, string>;
  compaction: {
    keepTurns: string;
    verbatimTurns: string;
    toolFloor: string;
  };
}

/** Every role with its label, and what an unset role falls back to. Roles without a fallback are required. */
const ROLES: { role: Role; label: string; fallback?: { role: Role; label: string } }[] = [
  { role: "agent", label: "fields.agent" },
  { role: "sentinel", label: "fields.sentinel" },
  { role: "title", label: "fields.title" },
  { role: "compaction", label: "fields.compaction", fallback: { role: "title", label: "compaction.modelDefault" } },
  { role: "memory_low", label: "fields.memoryLow", fallback: { role: "sentinel", label: "placeholders.memoryLowDefault" } },
  { role: "memory_high", label: "fields.memoryHigh", fallback: { role: "agent", label: "placeholders.memoryHighDefault" } },
];

function budgetCostValue(value: number | string | null | undefined): string {
  const trimmed = value === null || value === undefined ? "" : String(value).trim();
  if (!trimmed) return "";
  const normalized = trimmed.replace(",", ".");
  const parsed = Number(normalized);
  if (parsed === 0) return "";
  if (!Number.isFinite(parsed)) return trimmed;
  return parsed.toFixed(2);
}

function usdLimit(value: string, field: string, t: Translate): string | null {
  const cost = value.trim().replace(",", ".");
  if (cost && (!/^\d+(\.\d+)?$/.test(cost) || Number(cost) < 0)) {
    throw new Error(t("errors.number", { field }));
  }
  return cost ? budgetCostValue(cost) || null : null;
}

function boundedInt(value: string, field: string, min: number, t: Translate): number {
  const normalized = value.trim();
  const number = Number(normalized);
  if (!/^\d+$/.test(normalized) || number < min) {
    throw new Error(t("errors.minInt", { field, min }));
  }
  return number;
}

function draftFromDefaults({ default_models: models, default_budget: budget, compaction }: PlatformDefaultsInfo): DefaultsDraft {
  return {
    defaultModels: {
      agent: models.agent,
      sentinel: models.sentinel,
      title: models.title,
      compaction: models.compaction ?? "",
      memory_low: models.memory_low ?? "",
      memory_high: models.memory_high ?? "",
    },
    budget: {
      input_tokens: budget.input_tokens?.toString() ?? "",
      output_tokens: budget.output_tokens?.toString() ?? "",
      cost_usd: budgetCostValue(budget.cost_usd),
      equivalent_cost_usd: budgetCostValue(budget.equivalent_cost_usd),
      tool_calls: budget.tool_calls?.toString() ?? "",
      autonomous_tool_calls: budget.autonomous_tool_calls?.toString() ?? "",
    },
    compaction: {
      keepTurns: String(compaction.keep_turns),
      verbatimTurns: String(compaction.verbatim_tool_turns),
      toolFloor: String(compaction.tool_output_floor_tokens),
    },
  };
}

export function defaultsFromDraft({ defaultModels, budget, compaction }: DefaultsDraft, t: Translate): PlatformDefaultsInfo {
  for (const { role, label, fallback } of ROLES) {
    if (!fallback && !defaultModels[role]) throw new Error(t("errors.defaultRequired", { field: t(label) }));
  }
  return {
    default_models: {
      agent: defaultModels.agent,
      sentinel: defaultModels.sentinel,
      title: defaultModels.title,
      compaction: defaultModels.compaction || null,
      memory_low: defaultModels.memory_low || null,
      memory_high: defaultModels.memory_high || null,
    },
    default_budget: {
      input_tokens: numericLimit(budget.input_tokens, t("fields.inputTokens"), t),
      output_tokens: numericLimit(budget.output_tokens, t("fields.outputTokens"), t),
      cost_usd: usdLimit(budget.cost_usd, t("fields.costUsd"), t),
      equivalent_cost_usd: usdLimit(budget.equivalent_cost_usd, t("fields.equivalentCostUsd"), t),
      tool_calls: numericLimit(budget.tool_calls, t("fields.toolCalls"), t),
      autonomous_tool_calls: numericLimit(budget.autonomous_tool_calls, t("fields.autonomousToolCalls"), t),
    },
    compaction: {
      keep_turns: boundedInt(compaction.keepTurns, t("compaction.keepTurns"), 1, t),
      verbatim_tool_turns: boundedInt(compaction.verbatimTurns, t("compaction.verbatimTurns"), 0, t),
      tool_output_floor_tokens: boundedInt(compaction.toolFloor, t("compaction.toolFloor"), 1, t),
    },
  };
}

export function AdminDefaultsView({ server, token }: { server: string; token: string }) {
  const t = useTranslations("platformSettings");
  const [modelOptions, setModelOptions] = useState<AvailableModelInfo[]>([]);

  const load = useCallback(async () => {
    const [defaults, connections] = await Promise.all([getPlatformDefaults(server, token), getPlatformCatalog(server, token)]);
    setModelOptions(connections.filter(({ enabled }) => enabled).flatMap(({ prefix, provider, models }) => (
      models.filter(({ enabled, gone }) => enabled && !gone).map(({ id, name, max_input_tokens: limit, catalog, estimated_price }) => (
        { id, prefix, provider, name, max_input_tokens: limit ?? catalog?.context_window ?? null, price: catalog?.price ?? null, estimated_price }
      ))
    )));
    return draftFromDefaults(defaults);
  }, [server, token]);
  const form = usePlatformForm<DefaultsDraft>(load, async (draft) => (
    draftFromDefaults(await updatePlatformDefaults(server, token, defaultsFromDraft(draft, t)))
  ));
  const { saving, updateDraft } = form;

  return (
    <PlatformForm form={form}>
      {({ defaultModels, budget, compaction }) => {
        const updateBudget = (patch: Partial<DefaultsDraft["budget"]>) => updateDraft({ budget: { ...budget, ...patch } });
        const updateCompaction = (patch: Partial<DefaultsDraft["compaction"]>) => updateDraft({ compaction: { ...compaction, ...patch } });
        return (
          <>
            <Section title={t("sections.defaultModels")}>
              <RoleModelRows>
                {ROLES.map(({ role, label, fallback }) => (
                  <RoleModelRow
                    key={role}
                    role={role}
                    label={t(label)}
                    value={defaultModels[role]}
                    entries={withSelectedModelOption(modelOptions, defaultModels[role])}
                    onChange={(model) => updateDraft({ defaultModels: { ...defaultModels, [role]: model ?? "" } })}
                    disabled={saving}
                    forAllUsers
                    defaultLabel={t(fallback?.label ?? "placeholders.selectModel")}
                    defaultModels={fallback && defaultModels[fallback.role] ? [{ id: defaultModels[fallback.role] }] : undefined}
                  />
                ))}
              </RoleModelRows>
            </Section>

            <Section title={t("sections.defaultBudgets")}>
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
                <TextInput label={t("fields.inputTokens")} value={budget.input_tokens} disabled={saving} placeholder={t("placeholders.unlimited")} onChange={(input_tokens) => updateBudget({ input_tokens })} />
                <TextInput label={t("fields.outputTokens")} value={budget.output_tokens} disabled={saving} placeholder={t("placeholders.unlimited")} onChange={(output_tokens) => updateBudget({ output_tokens })} />
                <TextInput label={t("fields.costUsd")} value={budget.cost_usd} disabled={saving} placeholder={t("placeholders.unlimited")} onBlur={() => updateBudget({ cost_usd: budgetCostValue(budget.cost_usd) })} onChange={(cost_usd) => updateBudget({ cost_usd })} />
                <TextInput label={t("fields.equivalentCostUsd")} title={t("fields.equivalentCostUsdHint")} value={budget.equivalent_cost_usd} disabled={saving} placeholder={t("placeholders.unlimited")} onBlur={() => updateBudget({ equivalent_cost_usd: budgetCostValue(budget.equivalent_cost_usd) })} onChange={(equivalent_cost_usd) => updateBudget({ equivalent_cost_usd })} />
                <TextInput label={t("fields.toolCalls")} value={budget.tool_calls} disabled={saving} placeholder={t("placeholders.unlimited")} onChange={(tool_calls) => updateBudget({ tool_calls })} />
                <TextInput label={t("fields.autonomousToolCalls")} value={budget.autonomous_tool_calls} disabled={saving} placeholder={t("placeholders.unlimited")} onChange={(autonomous_tool_calls) => updateBudget({ autonomous_tool_calls })} />
              </div>
            </Section>

            <Section title={t("sections.compaction")}>
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                <TextInput label={t("compaction.keepTurns")} value={compaction.keepTurns} disabled={saving} onChange={(keepTurns) => updateCompaction({ keepTurns })} />
                <TextInput label={t("compaction.verbatimTurns")} value={compaction.verbatimTurns} disabled={saving} onChange={(verbatimTurns) => updateCompaction({ verbatimTurns })} />
                <TextInput label={t("compaction.toolFloor")} value={compaction.toolFloor} disabled={saving} onChange={(toolFloor) => updateCompaction({ toolFloor })} />
              </div>
            </Section>
          </>
        );
      }}
    </PlatformForm>
  );
}
