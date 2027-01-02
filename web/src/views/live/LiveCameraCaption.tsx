import { useCameraFriendlyName } from "@/hooks/use-camera-friendly-name";
import { CameraStatus } from "@/hooks/use-camera-statuses";
import { cn } from "@/lib/utils";
import { CameraConfig } from "@/types/frigateConfig";
import { useTranslation } from "react-i18next";
import { useMemo } from "react";
import { useCameraDisabledStates } from "@/hooks/use-camera-disabled-states";
import {
  LuCircleCheck,
  LuCircleHelp,
  LuTriangleAlert,
  LuVideoOff,
} from "react-icons/lu";

const STATUS = {
  working: { Icon: LuCircleCheck, className: "text-success" },
  offline: { Icon: LuTriangleAlert, className: "font-medium text-danger" },
  off: { Icon: LuVideoOff, className: "text-muted-foreground" },
  unknown: { Icon: LuCircleHelp, className: "text-muted-foreground" },
  stale: { Icon: LuCircleHelp, className: "text-muted-foreground" },
} as const;

type LiveCameraCaptionProps = {
  camera: CameraConfig;
  status: CameraStatus;
  /** Two tiles in a row on a phone leave room for small text only. */
  compact?: boolean;
  onClick: () => void;
};

/** Name and status under a camera tile on the default live dashboard. */
export default function LiveCameraCaption({
  camera,
  status,
  compact = false,
  onClick,
}: LiveCameraCaptionProps) {
  const { t } = useTranslation(["views/live"]);
  const name = useCameraFriendlyName(camera);
  const { Icon, className } = STATUS[status];
  const cameras = useMemo(() => [camera], [camera]);
  const [disabled] = useCameraDisabledStates(cameras);

  // The tile above is the keyboard and screen reader control for the camera;
  // a click here only makes the pointer target bigger.
  return (
    <div
      id={`camera-caption-${camera.name}`}
      data-testid={`camera-caption-${camera.name}`}
      data-status={status}
      className={cn(
        "flex cursor-pointer justify-between px-0.5",
        compact ? "flex-col gap-0.5" : "flex-wrap items-start gap-x-3 gap-y-1",
      )}
      onClick={onClick}
    >
      <span
        className={cn(
          "line-clamp-2 min-w-0 break-words font-semibold leading-snug",
          compact ? "text-sm" : "text-base xl:text-lg",
        )}
        title={name}
      >
        {name}
        {disabled.recordOff && (
          <LuVideoOff
            className="ml-1 inline size-4 text-danger"
            role="img"
            aria-label={t("recording.offWarning")}
          />
        )}
        {disabled.motionOff && (
          <LuTriangleAlert
            className="ml-1 inline size-4 text-danger"
            role="img"
            aria-label={t("motion.offWarning")}
          />
        )}
      </span>
      <span
        className={cn(
          "flex shrink-0 items-center gap-1.5",
          compact ? "text-xs" : "pt-0.5 text-sm",
          className,
        )}
      >
        <Icon className="size-4 shrink-0" aria-hidden />
        {t(`cameraStatus.${status}`)}
      </span>
    </div>
  );
}
