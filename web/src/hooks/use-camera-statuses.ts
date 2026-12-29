import { useCallback, useMemo, useSyncExternalStore } from "react";
import { getWsTopicValue, subscribeWsTopic } from "@/api/ws";
import { CameraConfig } from "@/types/frigateConfig";
import { isCameraOffline } from "./use-camera-activity";
import { useAutoFrigateStats } from "./use-stats";

/** `unknown` until the first stats arrive, or while the camera is starting. */
export type CameraStatus = "working" | "offline" | "off" | "unknown";

/** Live status of each given camera, in the same order. */
export function useCameraStatuses(cameras: CameraConfig[]): CameraStatus[] {
  const stats = useAutoFrigateStats();

  const subscribe = useCallback(
    (listener: () => void) => {
      const unsubscribes = cameras.map((camera) =>
        subscribeWsTopic(`${camera.name}/enabled/state`, listener),
      );
      return () => unsubscribes.forEach((unsubscribe) => unsubscribe());
    },
    [cameras],
  );

  // a string, so the snapshot is stable while nothing changes
  const switchedOff = useSyncExternalStore(subscribe, () =>
    cameras
      .map((camera) =>
        getWsTopicValue(`${camera.name}/enabled/state`) === "OFF" ? "1" : "0",
      )
      .join(""),
  );

  return useMemo(
    () =>
      cameras.map((camera, index) => {
        if (switchedOff[index] === "1") {
          return "off";
        }
        if (isCameraOffline(stats, camera.name)) {
          return "offline";
        }
        return stats?.cameras?.[camera.name]?.camera_fps
          ? "working"
          : "unknown";
      }),
    [cameras, stats, switchedOff],
  );
}
