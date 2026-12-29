import { NavLink } from "react-router-dom";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { TooltipPortal } from "@radix-ui/react-tooltip";
import { NavData } from "@/types/navigation";
import { IconType } from "react-icons";
import { cn } from "@/lib/utils";
import { useTranslation } from "react-i18next";

const variants = {
  // top bar
  primary: {
    base: "h-11 shrink-0 gap-2 rounded-lg px-3 text-base font-medium focus-visible:ring-inset",
    active: "bg-accent font-semibold text-foreground",
    inactive: "text-foreground hover:bg-muted",
  },
  // bottom bar
  secondary: {
    base: "h-full min-w-0 flex-1 flex-col gap-1 border-t-[3px] pb-[3px] text-xs font-medium focus-visible:ring-inset landscape:flex-row landscape:gap-2",
    active: "border-selected font-semibold text-foreground",
    inactive: "border-transparent text-foreground",
  },
};

type NavItemProps = {
  className?: string;
  item: NavData;
  Icon: IconType;
  onClick?: () => void;
  /** Show the title next to the icon instead of in a tooltip. */
  labelled?: boolean;
};

export default function NavItem({
  className,
  item,
  Icon,
  onClick,
  labelled = false,
}: NavItemProps) {
  const { t } = useTranslation(["common"]);
  if (item.enabled == false) {
    return;
  }

  const variant = variants[item.variant ?? "primary"];

  const link = (
    <NavLink
      to={item.url}
      onClick={onClick}
      className={({ isActive }) =>
        cn(
          "flex items-center justify-center whitespace-nowrap focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
          variant.base,
          variant[isActive ? "active" : "inactive"],
          className,
        )
      }
    >
      <Icon className="size-5 shrink-0" aria-hidden />
      <span
        className={cn(
          !labelled && "sr-only",
          labelled && item.variant != "secondary" && "sr-only lg:not-sr-only",
        )}
      >
        {t(item.title)}
      </span>
    </NavLink>
  );

  if (labelled) {
    return link;
  }

  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span className="shrink-0">{link}</span>
      </TooltipTrigger>
      <TooltipPortal>
        <TooltipContent side="bottom">
          <p>{t(item.title)}</p>
        </TooltipContent>
      </TooltipPortal>
    </Tooltip>
  );
}
