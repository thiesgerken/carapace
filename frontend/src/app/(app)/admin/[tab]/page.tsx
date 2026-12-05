import { AdminTabPanel } from "@/components/admin-tab-panel";
import { ADMIN_TABS, type AdminTab } from "@/lib/admin-tabs";

export const dynamicParams = false;

export function generateStaticParams() {
  return ADMIN_TABS.map((tab) => ({ tab }));
}

export default async function AdminTabPage({ params }: { params: Promise<{ tab: string }> }) {
  const { tab } = await params;
  return <AdminTabPanel tab={tab as AdminTab} />;
}
