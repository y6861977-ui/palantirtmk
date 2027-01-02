import { useContext, useMemo, useState } from "react";
import axios from "axios";
import { useForm, type Control } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { useTranslation } from "react-i18next";
import { LuCheck, LuEye, LuEyeOff } from "react-icons/lu";
import { baseUrl } from "@/api/baseUrl";
import { getLoginUrl } from "@/api/auth-redirect";
import Brand from "@/components/Brand";
import ActivityIndicator from "@/components/indicators/activity-indicator";
import { Button } from "@/components/ui/button";
import {
  Form,
  FormControl,
  FormDescription,
  FormField,
  FormItem,
  FormLabel,
  FormMessage,
} from "@/components/ui/form";
import { Input } from "@/components/ui/input";
import { AuthContext } from "@/context/auth-context";
import { cn } from "@/lib/utils";
import {
  getPasswordErrorMessage,
  getPasswordRequirements,
} from "@/utils/passwordUtil";

type FormValues = {
  oldPassword: string;
  password: string;
  confirmPassword: string;
};

/**
 * Shown instead of the whole interface while an administrator still has the
 * generated password: the server refuses everything else until it is changed.
 */
export default function FirstPasswordScreen() {
  const { t } = useTranslation(["components/auth", "views/settings"]);
  const { auth } = useContext(AuthContext);
  const username = auth.user?.username ?? "";
  const [isSaving, setIsSaving] = useState(false);

  const formSchema = useMemo(
    () =>
      z
        .object({
          oldPassword: z.string().min(1, t("firstPassword.errors.oldRequired")),
          password: z
            .string()
            .refine((value) => getPasswordRequirements(value).length, {
              message: t("users.dialog.passwordSetting.reasons.too_short", {
                ns: "views/settings",
              }),
            }),
          confirmPassword: z.string(),
        })
        .refine((data) => data.password === data.confirmPassword, {
          message: t("users.dialog.passwordSetting.doNotMatch", {
            ns: "views/settings",
          }),
          path: ["confirmPassword"],
        }),
    [t],
  );

  const form = useForm<FormValues>({
    resolver: zodResolver(formSchema),
    mode: "onTouched",
    defaultValues: { oldPassword: "", password: "", confirmPassword: "" },
  });
  const longEnough = getPasswordRequirements(form.watch("password")).length;

  const onSubmit = async ({ oldPassword, password }: FormValues) => {
    setIsSaving(true);
    try {
      await axios.put(
        `users/${username}/password`,
        { old_password: oldPassword, password },
        { headers: { "X-CSRF-TOKEN": 1 } },
      );
    } catch (error) {
      setIsSaving(false);
      const response = axios.isAxiosError(error) ? error.response : undefined;

      if (response?.status === 401 && !response.data?.message) {
        // not about the password: nginx refused, so the session is over
        window.location.href = getLoginUrl();
      } else if (response?.status === 401) {
        form.setError(
          "oldPassword",
          { message: t("firstPassword.errors.oldWrong") },
          { shouldFocus: true },
        );
      } else if (response?.status === 429) {
        form.setError("root", { message: t("form.errors.rateLimit") });
      } else if (response?.data?.reason) {
        form.setError(
          "password",
          {
            message:
              response.data.reason === "same_as_current"
                ? t("firstPassword.errors.same")
                : getPasswordErrorMessage(error, t),
          },
          { shouldFocus: true },
        );
      } else {
        form.setError("root", { message: t("firstPassword.errors.notSaved") });
      }
      return;
    }

    // the answer brought a new session; a full load starts everything with it
    window.location.reload();
  };

  return (
    <div className="h-dvh w-full overflow-y-auto bg-background">
      <main className="mx-auto flex min-h-full w-full max-w-md flex-col justify-center gap-6 p-6">
        <Brand className="self-center" />
        <div className="space-y-2">
          <h1 className="text-xl font-semibold">{t("firstPassword.title")}</h1>
          <p className="text-sm text-muted-foreground">
            {t("firstPassword.description")}
          </p>
        </div>

        <Form {...form}>
          <form
            onSubmit={form.handleSubmit(onSubmit)}
            className="space-y-4"
            noValidate
          >
            {/* tells a password manager whose password changes */}
            <input
              type="text"
              name="username"
              autoComplete="username"
              value={username}
              readOnly
              hidden
            />
            <PasswordField
              control={form.control}
              name="oldPassword"
              label={t("firstPassword.old")}
              hint={t("firstPassword.oldHint")}
              autoComplete="current-password"
              autoFocus
            />
            <PasswordField
              control={form.control}
              name="password"
              label={t("firstPassword.new")}
              hint={t("firstPassword.newHint")}
              autoComplete="new-password"
              hintDone={longEnough}
            />
            <PasswordField
              control={form.control}
              name="confirmPassword"
              label={t("firstPassword.repeat")}
              autoComplete="new-password"
            />

            {form.formState.errors.root && (
              <p role="alert" className="text-sm font-medium text-destructive">
                {form.formState.errors.root.message}
              </p>
            )}

            <div className="flex flex-col gap-2 pt-2">
              <Button
                type="submit"
                variant="select"
                className="w-full"
                disabled={isSaving}
              >
                {isSaving && <ActivityIndicator className="mr-2 size-4" />}
                {t("firstPassword.save")}
              </Button>
              <Button asChild variant="ghost" className="w-full">
                <a href={`${baseUrl}api/logout`}>{t("firstPassword.logout")}</a>
              </Button>
            </div>
          </form>
        </Form>
      </main>
    </div>
  );
}

type PasswordFieldProps = {
  control: Control<FormValues>;
  name: keyof FormValues;
  label: string;
  hint?: string;
  hintDone?: boolean;
  autoComplete: string;
  autoFocus?: boolean;
};

function PasswordField({
  control,
  name,
  label,
  hint,
  hintDone = false,
  autoComplete,
  autoFocus,
}: PasswordFieldProps) {
  const { t } = useTranslation(["views/settings"]);
  const [visible, setVisible] = useState(false);

  return (
    <FormField
      control={control}
      name={name}
      render={({ field }) => (
        <FormItem>
          <FormLabel>{label}</FormLabel>
          <div className="relative">
            <FormControl>
              <Input
                {...field}
                type={visible ? "text" : "password"}
                className="pr-12"
                autoComplete={autoComplete}
                autoCapitalize="off"
                autoCorrect="off"
                spellCheck={false}
                autoFocus={autoFocus}
              />
            </FormControl>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="absolute right-0 top-0 h-full px-3 hover:bg-transparent"
              aria-label={t(
                visible
                  ? "users.dialog.form.password.hide"
                  : "users.dialog.form.password.show",
              )}
              aria-pressed={visible}
              onClick={() => setVisible(!visible)}
            >
              {visible ? (
                <LuEyeOff className="size-4" />
              ) : (
                <LuEye className="size-4" />
              )}
            </Button>
          </div>
          {hint && (
            <FormDescription
              className={cn(
                "flex items-start gap-1.5 text-xs",
                hintDone && "text-success",
              )}
            >
              {hintDone && <LuCheck className="mt-0.5 size-3 shrink-0" />}
              {hint}
            </FormDescription>
          )}
          <FormMessage role="alert" />
        </FormItem>
      )}
    />
  );
}
