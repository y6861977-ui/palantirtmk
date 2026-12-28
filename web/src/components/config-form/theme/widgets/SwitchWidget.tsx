// Switch Widget - maps to shadcn/ui Switch
import { useContext } from "react";
import type { WidgetProps } from "@rjsf/utils";
import { useTranslation } from "react-i18next";
import { Switch } from "@/components/ui/switch";
import { AuthContext } from "@/context/auth-context";
import type { ConfigFormContext } from "@/types/configForm";

export function SwitchWidget(props: WidgetProps) {
  const { id, value, disabled, readonly, onChange, label, schema, registry } =
    props;
  const { auth } = useContext(AuthContext);
  const { t } = useTranslation(["views/settings"]);

  const formContext = registry?.formContext as ConfigFormContext | undefined;

  // Turning detection or motion off is admin-only, so the owner sees these
  // switches as unavailable; the value is left untouched so saving other
  // settings on the same page keeps working.
  // locked only while the saved value is on: turning detection or motion
  // off is admin-only, but an owner may turn it on again
  const ownerLocked =
    auth.user?.role === "site_owner" &&
    (formContext?.sectionPath === "detect" ||
      formContext?.sectionPath === "motion") &&
    id.endsWith("_enabled") &&
    value === true;

  if (ownerLocked) {
    return (
      <div className="flex flex-col gap-1.5">
        <Switch
          id={id}
          checked={typeof value === "undefined" ? false : value}
          disabled={true}
          aria-label={label || schema.title || "Toggle"}
        />
        <p className="text-xs text-muted-foreground">
          {t("configForm.ownerLockedSwitch")}
        </p>
      </div>
    );
  }

  return (
    <Switch
      id={id}
      checked={typeof value === "undefined" ? false : value}
      disabled={disabled || readonly}
      onCheckedChange={(checked) => onChange(checked)}
      aria-label={label || schema.title || "Toggle"}
    />
  );
}
