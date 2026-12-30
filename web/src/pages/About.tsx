import Brand from "@/components/Brand";
import { useTranslation } from "react-i18next";
import license from "../../../LICENSE?raw";

export default function About() {
  const { t } = useTranslation("common");
  return (
    <main className="h-full overflow-auto p-4 md:p-8">
      <div className="mx-auto max-w-3xl space-y-6">
        <h1 className="text-2xl font-semibold">{t("product.about")}</h1>
        <Brand />
        <p>{t("product.basedOn", { upstream: "Frigate" })}</p>
        <h2 className="text-lg font-medium">{t("product.license")}</h2>
        <pre className="whitespace-pre-wrap break-words rounded-lg bg-secondary p-4 text-sm">
          {license}
        </pre>
      </div>
    </main>
  );
}
