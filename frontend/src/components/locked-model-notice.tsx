import Link from "next/link";
import { useTranslations } from "next-intl";

import type { LockedRole } from "@/components/chatgpt-connection";

/** Says above the composer that the next message would use a model the user can't use yet. */
export function LockedModelNotice({ locked }: { locked: LockedRole[] }) {
  const t = useTranslations("modelPicker");
  return (
    <>
      {t("lockedNotice", { count: locked.length, role: locked[0].role, model: locked[0].model })}{" "}
      <Link href="/settings/account#chatgpt" className="font-medium underline underline-offset-2">{t("connect")}</Link>
    </>
  );
}
