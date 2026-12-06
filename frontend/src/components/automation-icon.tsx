"use client";

// One @font-face per unicode-range chunk: a browser fetches only the chunks of the emoji it draws.
import "@fontsource/noto-emoji/400.css";
import { Workflow } from "lucide-react";
import { cn } from "@/lib/utils";

const VARIATION_SELECTOR_16 = /️/g;

/**
 * An automation's icon, drawn monochrome in the text colour, or the generic automation icon without one.
 * Decorative: the automation's name always stands next to it.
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
