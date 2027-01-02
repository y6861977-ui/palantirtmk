import { cn } from "@/lib/utils";
import { PRODUCT_MARK } from "@/branding";
export default function Logo({ className }: { className?: string }) {
  return (
    <svg
      viewBox={PRODUCT_MARK.viewBox}
      data-product-mark
      className={cn("text-selected", className)}
      aria-hidden
    >
      <rect {...PRODUCT_MARK.background} fill="currentColor" />
      <g
        className="stroke-selected-foreground"
        fill="none"
        strokeWidth={PRODUCT_MARK.strokeWidth}
        strokeLinecap={PRODUCT_MARK.strokeLinecap}
      >
        <path d={PRODUCT_MARK.path} />
        <circle {...PRODUCT_MARK.lens} />
      </g>
    </svg>
  );
}
