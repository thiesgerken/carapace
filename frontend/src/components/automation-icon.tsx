"use client";

import { Workflow } from "lucide-react";
import { cn } from "@/lib/utils";

const VARIATION_SELECTOR_16 = /\uFE0F/g;

/**
 * An automation's icon, drawn monochrome in the text colour with Noto Emoji (see `globals.css`), or the generic
 * automation icon without one. The sidebar draws a session title's emoji with it too when the browser asks for
 * monochrome session emoji. Decorative: the name or title always stands next to it.
 */
export function AutomationIcon({ icon, size, className }: { icon: string | null | undefined; size: number; className?: string }) {
  if (!icon) return <Workflow size={size} className={cn("shrink-0", className)} aria-hidden="true" />;
  return (
    <span
      aria-hidden="true"
      className={cn("inline-flex shrink-0 items-center justify-center leading-none", className)}
      // VS16 asks for the emoji presentation, for which Chrome takes the colour system font even here.
      style={{ width: size, height: size, fontSize: size, fontFamily: "'Noto Emoji'" }}
    >
      {icon.replace(VARIATION_SELECTOR_16, "")}
    </span>
  );
}
