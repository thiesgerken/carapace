"use client";

import { useLayoutEffect, useRef, type ReactNode } from "react";
import { cn } from "@/lib/utils";
import type { ToolCallActivity } from "@/lib/tool-call-status";

const SWEEP_MS = 1_500;

/** The overlay paints only the glint; the real label keeps its color and is read once. */
export function ToolActivityText({ children, activity, row = false }: {
  children: ReactNode;
  activity?: ToolCallActivity;
  row?: boolean;
}) {
  const overlay = useRef<HTMLSpanElement>(null);
  const active = activity !== undefined;
  useLayoutEffect(() => {
    if (active && overlay.current) {
      // A new or re-opened row joins the same phase as the rows already on screen.
      overlay.current.style.animationDelay = `-${performance.now() % SWEEP_MS}ms`;
    }
  }, [active]);

  if (!activity) return children;
  return (
    <span className={cn("relative min-w-0", row
      ? "flex items-[inherit] gap-[inherit]"
      : "inline-block max-w-full truncate align-bottom")}>
      {children}
      <span
        ref={overlay}
        aria-hidden="true"
        data-tool-activity={activity}
        className={cn("tool-activity-sweep pointer-events-none absolute inset-0 hidden truncate select-none", row && "tool-activity-sweep-row items-[inherit] gap-[inherit]")}
        style={{ animationDuration: `${SWEEP_MS}ms` }}
      >
        {children}
      </span>
    </span>
  );
}
