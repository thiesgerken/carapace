"use client";

import { useTranslations } from "next-intl";
import { useCallback } from "react";

import type { ModelPickerProps } from "@/components/model-picker";
import { useKeyedFetch } from "@/hooks/use-keyed-fetch";
import { getUserSettings, type EffectiveDefaultModel, type EffectiveDefaultModels } from "@/lib/api";

/** The model of each role where nothing is selected, as the server works it out. Null until loaded, and if that fails. */
export function useDefaultModels(server: string, token: string): EffectiveDefaultModels | null {
  const load = useCallback(() => getUserSettings(server, token), [server, token]);
  const outcome = useKeyedFetch(server, load);
  return outcome !== null && "value" in outcome ? outcome.value.effective_default_models : null;
}

/** What a picker calls the choice of no model: "Platform default" only if nothing behind it is the user's own. */
export function useDefaultLabel(): (defaults: EffectiveDefaultModel[]) => string {
  const t = useTranslations();
  return (defaults) => (
    t(defaults.length > 0 && defaults.every(({ own }) => !own) ? "accountSettings.defaults.platformDefault" : "commandResult.models.default")
  );
}

/** The picker props for a role's default. */
export function useDefaultChoice(): (defaultModel: EffectiveDefaultModel | undefined) => Pick<ModelPickerProps, "defaultLabel" | "defaultModels"> {
  const label = useDefaultLabel();
  return (defaultModel) => ({
    defaultLabel: label(defaultModel ? [defaultModel] : []),
    defaultModels: defaultModel ? [{ id: defaultModel.model }] : undefined,
  });
}
