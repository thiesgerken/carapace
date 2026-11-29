export const INSPECTOR_TABS = ["session", "usage", "environment", "content"] as const;

export type InspectorTab = (typeof INSPECTOR_TABS)[number];

export function isInspectorTab(value: string | null): value is InspectorTab {
  return INSPECTOR_TABS.some((tab) => tab === value);
}

/** The tabs the inspector offers: Content only while it has something to show. */
export function visibleInspectorTabs(hasContent: boolean): readonly InspectorTab[] {
  return hasContent ? INSPECTOR_TABS : INSPECTOR_TABS.filter((tab) => tab !== "content");
}

/** *selected* if offered, else Session. The choice stays stored, so Content returns once a session has some. */
export function shownInspectorTab(selected: InspectorTab, visible: readonly InspectorTab[]): InspectorTab {
  return visible.includes(selected) ? selected : "session";
}
