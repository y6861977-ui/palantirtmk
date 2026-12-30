import NavItem from "./NavItem";
import { IoIosWarning } from "react-icons/io";
import { Drawer, DrawerContent, DrawerTrigger } from "../ui/drawer";
import useStatusMessages from "@/hooks/use-status-messages";
import StatusMessageList from "../StatusMessageList";
import { useIsAdmin } from "@/hooks/use-is-admin";
import GeneralSettings from "../menu/GeneralSettings";
import useNavigation from "@/hooks/use-navigation";
import { cn } from "@/lib/utils";
import { useTranslation } from "react-i18next";
import { isPWA } from "@/utils/isPWA";

function Bottombar() {
  const { t } = useTranslation(["common"]);
  const navItems = useNavigation("secondary");

  return (
    <nav
      data-bottombar="true"
      aria-label={t("menu.nav.label")}
      className={cn(
        "absolute inset-x-0 bottom-0 z-10 flex flex-row items-stretch border-t border-secondary-highlight bg-background_alt px-1",
        isPWA
          ? "h-[calc(var(--bottombar-height)+env(safe-area-inset-bottom))] pb-[env(safe-area-inset-bottom)] landscape:pl-[env(safe-area-inset-left)] landscape:pr-[env(safe-area-inset-right)]"
          : "h-[var(--bottombar-height)]",
      )}
    >
      {navItems.map((item) => (
        <NavItem key={item.id} item={item} Icon={item.icon} labelled />
      ))}
      <GeneralSettings />
      <StatusAlertNav />
    </nav>
  );
}

function StatusAlertNav() {
  const { t } = useTranslation(["common"]);
  const messages = useStatusMessages();

  const isAdmin = useIsAdmin();

  // problems link to admin-only pages
  if (!isAdmin || messages.length === 0) {
    return;
  }

  return (
    <Drawer>
      <DrawerTrigger asChild>
        <button
          type="button"
          data-testid="status-alert-trigger"
          aria-label={t("menu.nav.problems")}
          className="flex w-12 shrink-0 items-center justify-center focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
        >
          <IoIosWarning className="size-6 text-danger" />
        </button>
      </DrawerTrigger>
      <DrawerContent className="mx-1 max-h-[75dvh] overflow-hidden rounded-t-2xl p-2">
        <StatusMessageList
          messages={messages}
          className="scrollbar-container w-full overflow-y-auto overflow-x-hidden px-4 py-4"
        />
      </DrawerContent>
    </Drawer>
  );
}

export default Bottombar;
