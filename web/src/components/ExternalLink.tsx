import { forwardRef, type ComponentPropsWithoutRef } from "react";
import { isUpstreamLink } from "@/branding";

/** Keep upstream support destinations out of the customer interface. */
const ExternalLink = forwardRef<
  HTMLAnchorElement,
  ComponentPropsWithoutRef<"a">
>(({ href, ...props }, ref) =>
  isUpstreamLink(href) ? null : <a ref={ref} href={href} {...props} />,
);
ExternalLink.displayName = "ExternalLink";
export default ExternalLink;
