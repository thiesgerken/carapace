"use client";

import { useId, type ReactNode } from "react";
import type { LucideIcon } from "lucide-react";
import { SwitchTrack } from "@/components/switch-row";
import { cn } from "@/lib/utils";

/** A group of options in an inset block of its own. */
export function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-2.5 rounded-xl bg-inset px-3.5 pt-3 pb-3.5">
      <h3 className="text-[13px] font-semibold">{title}</h3>
      {children}
    </section>
  );
}

/** Two or more choices side by side, the chosen one raised. */
export function Segmented<T extends string | boolean>({
  label,
  value,
  options,
  disabled,
  onChange,
}: {
  label: string;
  value: T;
  options: { value: T; label: string; disabled?: boolean; title?: string }[];
  disabled: boolean;
  onChange: (value: T) => void;
}) {
  return (
    <div role="group" aria-label={label} className="flex rounded-lg bg-background p-[3px]">
      {options.map((option) => (
        <button
          key={String(option.value)}
          type="button"
          aria-pressed={value === option.value}
          disabled={disabled || option.disabled}
          title={option.title}
          onClick={() => onChange(option.value)}
          className={cn(
            "min-h-[30px] flex-1 rounded-md px-2.5 py-1 text-[13px] leading-tight text-balance transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50",
            value === option.value ? "bg-muted font-medium text-foreground" : "text-muted-foreground hover:text-foreground",
          )}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

/**
 * A switch as one quiet row. The explanation is its tooltip; an option that lowers a safeguard or costs tokens says so
 * in a muted *hint* below its label, so its switch keeps the colour of every other one.
 */
export function OptionSwitch({
  icon: Icon,
  label,
  help,
  hint,
  checked,
  disabled,
  onChange,
}: {
  icon: LucideIcon;
  label: string;
  help: string;
  hint?: string;
  checked: boolean;
  disabled: boolean;
  onChange: (checked: boolean) => void;
}) {
  const hintId = useId();
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      aria-describedby={hint ? hintId : undefined}
      title={help}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className="-mx-1.5 flex min-h-[30px] items-center gap-2.5 rounded-md px-1.5 text-left text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-60"
    >
      <Icon className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
      <span className="flex min-w-0 flex-1 flex-col">
        <span>{label}</span>
        {hint ? <span id={hintId} className="text-xs text-muted-foreground">{hint}</span> : null}
      </span>
      <SwitchTrack checked={checked} small />
    </button>
  );
}
