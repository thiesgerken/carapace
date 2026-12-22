"use client";

import { useTranslations } from "next-intl";
import { useId } from "react";

import { ModelPicker, type ModelPickerProps } from "@/components/model-picker";
import { ROLE_ICONS } from "@/components/model-row";
import type { ModelRole } from "@/lib/model-roles";

/** The default models of several roles, one below the other. */
export function RoleModelRows({ children }: { children: React.ReactNode }) {
  return <div className="divide-y divide-border/60 rounded-xl bg-inset">{children}</div>;
}

/** The default model of a *role*: what the role does, and the picker for it. */
export function RoleModelRow({ role, label, ...picker }: { role: ModelRole; label: string } & Omit<ModelPickerProps, "labelId" | "descriptionId">) {
  const t = useTranslations("modelRoles");
  const id = useId();
  const Icon = ROLE_ICONS[role];
  return (
    <div className="grid items-center gap-x-6 gap-y-2 px-4 py-3 md:grid-cols-[minmax(0,1fr)_minmax(0,26rem)]">
      <div className="flex items-center gap-3">
        <span className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-muted text-muted-foreground"><Icon aria-hidden="true" className="h-4 w-4" /></span>
        <div className="min-w-0">
          <div id={`${id}-label`} className="text-sm font-medium">{label}</div>
          <div id={`${id}-description`} className="text-xs text-muted-foreground">{t(role)}</div>
        </div>
      </div>
      <ModelPicker {...picker} labelId={`${id}-label`} descriptionId={`${id}-description`} />
    </div>
  );
}
