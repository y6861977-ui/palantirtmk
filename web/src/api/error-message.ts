import i18n from "@/utils/i18n";

/** Translate stable server messages without rewriting arbitrary diagnostics. */
export function translateApiMessage(message: unknown): unknown {
  if (typeof message !== "string") return message;
  const keys: Record<string, string> = {
    "Action log unavailable, action cancelled":
      "apiErrors.actionLogUnavailable",
    "Password cannot be empty": "apiErrors.passwordEmpty",
    "Password is too common or simple; choose a less predictable password":
      "apiErrors.passwordWeak",
    "Password repeats the same characters; choose a less predictable password":
      "apiErrors.passwordWeak",
    "Password must not contain the product name": "apiErrors.passwordProduct",
    "Password must not contain the username": "apiErrors.passwordUsername",
  };
  const length = /^Password must be at least (\d+) characters long$/.exec(
    message,
  );
  if (length)
    return i18n.t("apiErrors.passwordLength", {
      length: length[1],
      ns: "common",
    });
  return keys[message] ? i18n.t(keys[message], { ns: "common" }) : message;
}
