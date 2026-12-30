import { cn } from "@/lib/utils";
import { useTranslation } from "react-i18next";

type BrandProps = {
  className?: string;
  nameClassName?: string;
};

/**
 * The product mark and name. The name is a placeholder: change `product.name`
 * in the `common` locale files to rename it everywhere this is used.
 */
export default function Brand({ className, nameClassName }: BrandProps) {
  const { t } = useTranslation(["common"]);

  return (
    <span className={cn("flex min-w-0 items-center gap-3", className)}>
      <svg
        viewBox="0 0 32 32"
        className="size-9 shrink-0 text-selected"
        aria-hidden
      >
        <rect width="32" height="32" rx="8" fill="currentColor" />
        <g
          className="stroke-selected-foreground"
          fill="none"
          strokeWidth="2.2"
          strokeLinecap="round"
        >
          <path d="M8 13V10a2 2 0 0 1 2-2h3M19 8h3a2 2 0 0 1 2 2v3M24 19v3a2 2 0 0 1-2 2h-3M13 24h-3a2 2 0 0 1-2-2v-3" />
          <circle cx="16" cy="16" r="3.6" />
        </g>
      </svg>
      <span className={cn("truncate font-semibold", nameClassName)}>
        {t("product.name")}
      </span>
    </span>
  );
}
