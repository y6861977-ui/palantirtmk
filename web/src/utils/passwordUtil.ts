import type { TFunction } from "i18next";

export const getPasswordRequirements = (password: string) => ({
  length: password?.length >= 12,
});

/** The refusal of a user or password request in the language of the user. */
export const getPasswordErrorMessage = (
  error: unknown,
  t: TFunction,
  fallback = "Unknown error",
): string => {
  const data = (
    error as {
      response?: {
        data?: { message?: string; detail?: string; reason?: string };
      };
    }
  ).response?.data;
  const message = data?.message || data?.detail || fallback;

  return data?.reason
    ? t(`users.dialog.passwordSetting.reasons.${data.reason}`, {
        ns: "views/settings",
        defaultValue: message,
      })
    : message;
};
