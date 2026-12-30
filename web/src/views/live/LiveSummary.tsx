import { Button } from "@/components/ui/button";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { TooltipPortal } from "@radix-ui/react-tooltip";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { resolveCameraName } from "@/hooks/use-camera-friendly-name";
import { CameraStatus } from "@/hooks/use-camera-statuses";
import { useIsAdmin } from "@/hooks/use-is-admin";
import { CameraConfig, FrigateConfig } from "@/types/frigateConfig";
import { useMemo } from "react";
import { isMobile } from "react-device-detect";
import { useTranslation } from "react-i18next";
import { LuInfo, LuPlus, LuTriangleAlert } from "react-icons/lu";
import { Link } from "react-router-dom";
import useSWR from "swr";

const MAX_NAMES = 3;

type LiveSummaryProps = {
  cameras: CameraConfig[];
  statuses: CameraStatus[];
  inGroup?: boolean;
};

/** Says in words how many of the shown cameras work, and which do not. */
export default function LiveSummary({
  cameras,
  statuses,
  inGroup = false,
}: LiveSummaryProps) {
  const { t } = useTranslation(["views/live"]);
  const { data: config } = useSWR<FrigateConfig>("config");
  const isAdmin = useIsAdmin();
  // A popover gives touch users a reliable tap-to-open/tap-to-close bubble.
  const InfoContainer = isMobile ? Popover : Tooltip;
  const InfoTrigger = isMobile ? PopoverTrigger : TooltipTrigger;
  const InfoContent = isMobile ? PopoverContent : TooltipContent;
  const infoContent = (
    <InfoContent className="max-w-80 text-sm" side="bottom">
      {t("summary.source")}
    </InfoContent>
  );

  const total = statuses.filter((status) => status !== "off").length;
  const working = statuses.filter((status) => status === "working").length;
  const offline = useMemo(
    () =>
      cameras
        .filter((_, index) => statuses[index] === "offline")
        .map((camera) => resolveCameraName(config, camera)),
    [cameras, statuses, config],
  );

  const title = useMemo(() => {
    if (
      cameras.length === 0 ||
      (working === 0 &&
        statuses.some((status) => status === "unknown" || status === "stale"))
    ) {
      return t("summary.title");
    }
    if (total === 0) {
      return t("summary.allOff");
    }
    if (inGroup) {
      return t("summary.group", { online: working, total });
    }
    if (working === total) {
      return t("summary.all", { count: total });
    }
    if (working === 0) {
      return t("summary.none");
    }
    return t("summary.some", { count: working, total });
  }, [cameras.length, statuses, working, total, inGroup, t]);

  const names = offline
    .slice(0, MAX_NAMES)
    .map((name) => t("summary.quoted", { name }))
    .join(", ");
  const rest = offline.length - MAX_NAMES;

  return (
    <div
      data-testid="live-summary"
      className="flex flex-wrap items-center justify-between gap-x-4 gap-y-3"
    >
      <div className="flex min-w-0 flex-1 items-center gap-1">
        <h1 className="min-w-0 text-2xl font-semibold leading-tight xl:text-[1.75rem]">
          {title}
        </h1>
        {total > 0 && (
          <InfoContainer>
            <InfoTrigger asChild>
              <Button
                variant="ghost"
                size="icon"
                className="size-11 shrink-0 text-muted-foreground"
                aria-label={t("summary.statusInfo")}
              >
                <LuInfo className="size-5" aria-hidden />
              </Button>
            </InfoTrigger>
            {isMobile ? (
              infoContent
            ) : (
              <TooltipPortal>{infoContent}</TooltipPortal>
            )}
          </InfoContainer>
        )}
      </div>
      {isAdmin && (
        <Button
          asChild
          variant="outline"
          className="h-11 gap-2 px-3 text-base sm:px-4"
        >
          <Link to="/settings?page=cameraManagement">
            <LuPlus className="size-5" aria-hidden />
            <span className="sr-only sm:not-sr-only">
              {t("summary.addCamera")}
            </span>
          </Link>
        </Button>
      )}
      {offline.length > 0 && (
        <div
          role="status"
          className="flex w-full flex-wrap items-center gap-x-4 gap-y-1 rounded-lg bg-danger-soft px-4 py-1.5 text-danger"
        >
          <span className="flex min-w-0 items-center gap-2 font-medium">
            <LuTriangleAlert className="size-5 shrink-0" aria-hidden />
            <span className="min-w-0 break-words">
              {t("summary.offline", { count: offline.length, names })}
              {rest > 0 && ` ${t("summary.offlineMore", { count: rest })}`}
            </span>
          </span>
          <Popover>
            <PopoverTrigger asChild>
              <Button
                variant="link"
                className="h-8 px-0 text-base text-danger underline"
              >
                {t("summary.help.button")}
              </Button>
            </PopoverTrigger>
            <PopoverContent align="start" className="w-80 max-w-[90vw]">
              <h2 className="mb-2 font-semibold">{t("summary.help.title")}</h2>
              <ol className="list-decimal space-y-2 pl-5 text-sm">
                <li>{t("summary.help.power")}</li>
                <li>{t("summary.help.cable")}</li>
                <li>{t("summary.help.restart")}</li>
              </ol>
              <p className="mt-3 text-sm text-muted-foreground">
                {isAdmin
                  ? t("summary.help.admin")
                  : t("summary.help.callAdmin")}
              </p>
              {isAdmin && (
                <Link
                  to="/system#health"
                  className="mt-2 inline-block text-sm font-medium underline"
                >
                  {t("summary.help.health")}
                </Link>
              )}
            </PopoverContent>
          </Popover>
        </div>
      )}
    </div>
  );
}
