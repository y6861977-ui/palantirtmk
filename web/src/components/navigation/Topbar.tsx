import Brand from "../Brand";
import NavItem from "./NavItem";
import { Link } from "react-router-dom";
import { LuSettings } from "react-icons/lu";
import { useTranslation } from "react-i18next";
import GeneralSettings from "../menu/GeneralSettings";
import AccountSettings from "../menu/AccountSettings";
import useNavigation, { ID_EXPORT } from "@/hooks/use-navigation";
import { NavData } from "@/types/navigation";
import { useEffect, useState } from "react";

const SETTINGS_ITEM: NavData = {
  id: 0,
  icon: LuSettings,
  title: "menu.settings",
  url: "/settings",
};

function Topbar() {
  const { t } = useTranslation(["common"]);
  const navItems = useNavigation();
  const [compact, setCompact] = useState(() => window.innerWidth < 900);
  useEffect(() => {
    const query = window.matchMedia("(max-width: 899px)");
    const update = () => setCompact(query.matches);
    update();
    query.addEventListener("change", update);
    return () => query.removeEventListener("change", update);
  }, []);

  // everyday pages carry a label, the admin and development ones after them
  // only an icon, so the row still fits a small laptop
  const mainItems = navItems.filter((item) => item.id <= ID_EXPORT);
  const extraItems = navItems.filter((item) => item.id > ID_EXPORT);

  return (
    <header
      data-testid="topbar"
      className="absolute inset-x-0 top-0 z-10 flex h-[var(--topbar-height)] items-center gap-1 border-b border-secondary-highlight bg-background_alt px-1 md:gap-4 md:px-4 xl:px-6"
    >
      <Link
        to="/"
        aria-label={t("product.name")}
        className="shrink-0 rounded-lg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
      >
        <Brand nameClassName="hidden text-lg xl:block" />
      </Link>
      <nav
        aria-label={t("menu.nav.label")}
        className="flex h-full min-w-0 flex-1 items-center gap-1 overflow-x-auto px-1 xl:justify-center"
      >
        {[...mainItems, SETTINGS_ITEM].map((item) => (
          <NavItem
            key={item.id}
            item={item}
            Icon={item.icon}
            labelled={!compact}
            className={compact ? "size-11 min-h-11 min-w-11 p-0" : undefined}
          />
        ))}
        {!compact &&
          extraItems.map((item) => (
            <NavItem key={item.id} item={item} Icon={item.icon} />
          ))}
      </nav>
      <div className="flex shrink-0 items-center gap-1 md:gap-2">
        <GeneralSettings />
        <AccountSettings />
      </div>
    </header>
  );
}

export default Topbar;
