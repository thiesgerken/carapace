export const ADMIN_TABS = ["models", "users", "sandboxes"] as const;

export type AdminTab = (typeof ADMIN_TABS)[number];
