"use client";

import { DynamicIcon, iconNames, type IconName } from "lucide-react/dynamic";

import { cn } from "@/lib/utils";

const LUCIDE = "lucide:";
const lucideNames: ReadonlySet<string> = new Set(iconNames);

/**
 * A skill's `icon` from mkSkill: an emoji as text, `lucide:<name>` as that lucide icon, loaded on demand. None, and a
 * lucide name this version doesn't have (renamed or removed), show nothing. Decorative: the skill's name says it all.
 */
export function SkillIcon({ icon, className }: { icon: string | null | undefined; className?: string }) {
  if (!icon) return null;
  if (!icon.startsWith(LUCIDE)) {
    return (
      <span aria-hidden="true" className={cn("inline-flex shrink-0 items-center justify-center leading-none", className)}>
        {icon}
      </span>
    );
  }
  const name = icon.slice(LUCIDE.length);
  // Checked first: DynamicIcon logs an error for an unknown name.
  if (!lucideNames.has(name)) return null;
  return <DynamicIcon name={name as IconName} aria-hidden="true" className={cn("shrink-0", className)} />;
}
