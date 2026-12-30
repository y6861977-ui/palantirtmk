import { cn } from "@/lib/utils";
import Logo from "./Logo";
import { PRODUCT_NAME } from "@/branding";

type BrandProps = {
  className?: string;
  nameClassName?: string;
};

/** Shared product identity. */
export default function Brand({ className, nameClassName }: BrandProps) {
  return (
    <span className={cn("flex min-w-0 items-center gap-3", className)}>
      <Logo className="size-9 shrink-0" />
      <span className={cn("truncate font-semibold", nameClassName)}>
        {PRODUCT_NAME}
      </span>
    </span>
  );
}
