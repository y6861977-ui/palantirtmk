import { cn } from "@/lib/utils";
import { PRODUCT_MARK_PATH } from "@/branding";
export default function Logo({ className }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 32 32"
      data-product-mark
      className={cn("text-selected", className)}
      aria-hidden
    >
      <rect width="32" height="32" rx="8" fill="currentColor" />
      <g
        className="stroke-selected-foreground"
        fill="none"
        strokeWidth="2.2"
        strokeLinecap="round"
      >
        <path d={PRODUCT_MARK_PATH} />
        <circle cx="16" cy="16" r="3.6" />
      </g>
    </svg>
  );
}
