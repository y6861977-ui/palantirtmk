import { useEnabledState, useRecordingsState, useWs } from "@/api/ws";
import { useIsAdmin } from "@/hooks/use-is-admin";
import { CameraConfig } from "@/types/frigateConfig";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Link } from "react-router-dom";
import { CameraNameLabel } from "./FriendlyNameLabel";
import axios from "axios";
import { mutate } from "swr";
import { useState } from "react";
import { toast } from "sonner";

/** Reflect acknowledged runtime state; a click alone is not proof of recovery. */
export default function CameraDisabledNotice({
  camera,
}: {
  camera: CameraConfig;
}) {
  const { t } = useTranslation("views/live");
  const isAdmin = useIsAdmin();
  const [saving, setSaving] = useState(false);
  const recording = useRecordingsState(camera.name);
  const enabled = useEnabledState(camera.name);
  const cameraEnabled = enabled.payload
    ? enabled.payload === "ON"
    : camera.enabled;
  const motion = useWs(
    `${camera.name}/motion/state`,
    `${camera.name}/motion/set`,
  );
  const recordOff = recording.payload
    ? recording.payload === "OFF"
    : !camera.record.enabled;
  const motionOff = motion.value.payload
    ? motion.value.payload === "OFF"
    : camera.motion.enabled === false;
  const hasRecordingStream = camera.ffmpeg.inputs.some((input) =>
    input.roles.includes("record"),
  );
  const enableRecording = async () => {
    if (camera.record.enabled_in_config) {
      recording.send("ON");
      return;
    }
    setSaving(true);
    try {
      await axios.put("config/set", {
        requires_restart: 0,
        update_topic: `config/cameras/${camera.name}/record`,
        config_data: {
          cameras: { [camera.name]: { record: { enabled: true } } },
        },
      });
      await mutate("config");
      recording.send("ON");
    } catch {
      toast.error(t("recording.enableFailed"));
    } finally {
      setSaving(false);
    }
  };
  if (!cameraEnabled || (!recordOff && !motionOff)) return null;
  return (
    <div
      data-testid={`camera-disabled-${camera.name}`}
      className="space-y-2 rounded-lg border border-danger/40 bg-background_alt p-3 text-sm"
      role="status"
    >
      <CameraNameLabel
        camera={camera}
        className="block break-words font-medium"
      />
      {recordOff && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span>{t("recording.offWarning")}</span>
          {isAdmin &&
            (camera.record.enabled_in_config || hasRecordingStream ? (
              <Button
                size="sm"
                variant="outline"
                disabled={saving}
                onClick={enableRecording}
              >
                {t("recording.enable")}
              </Button>
            ) : (
              <Button size="sm" variant="outline" asChild>
                <Link
                  to={`/settings?page=cameraRecording&camera=${encodeURIComponent(camera.name)}`}
                >
                  {t("recording.configure")}
                </Link>
              </Button>
            ))}
        </div>
      )}
      {motionOff && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span>{t("motion.offWarning")}</span>
          {isAdmin && (
            <Button
              size="sm"
              variant="outline"
              onClick={() => motion.send("ON")}
            >
              {t("motion.enable")}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
