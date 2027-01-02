import { useCameraDisabledStates } from "@/hooks/use-camera-disabled-states";
import { CameraConfig } from "@/types/frigateConfig";
import { useTranslation } from "react-i18next";
import CameraDisabledNotice from "./CameraDisabledNotice";

export default function CameraDisabledSummary({
  cameras,
}: {
  cameras: CameraConfig[];
}) {
  const { t } = useTranslation("views/live");
  const states = useCameraDisabledStates(cameras);
  const recordings = states.filter((state) => state.recordOff).length;
  const motion = states.filter((state) => state.motionOff).length;
  if (!recordings && !motion) return null;
  return (
    <details
      data-testid="camera-disabled-summary"
      className="rounded-lg border border-danger/40 bg-background_alt text-sm"
    >
      <summary className="cursor-pointer rounded-lg p-3 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
        {recordings > 0 && (
          <span>{t("recording.offCount", { count: recordings })}</span>
        )}
        {recordings > 0 && motion > 0 && <span aria-hidden> · </span>}
        {motion > 0 && <span>{t("motion.offCount", { count: motion })}</span>}
      </summary>
      <div className="max-h-56 space-y-2 overflow-y-auto p-2">
        {cameras.map((camera) => (
          <CameraDisabledNotice key={camera.name} camera={camera} />
        ))}
      </div>
    </details>
  );
}
