import { getWsTopicValue, subscribeWsTopic } from "@/api/ws";
import { CameraConfig } from "@/types/frigateConfig";
import { useCallback, useMemo, useSyncExternalStore } from "react";

const features = ["enabled", "recordings", "motion"] as const;

/** Use acknowledged camera state, with configuration as the initial fallback. */
export function useCameraDisabledStates(cameras: CameraConfig[]) {
  const subscribe = useCallback(
    (listener: () => void) => {
      const unsubscribe = cameras.flatMap((camera) =>
        features.map((feature) =>
          subscribeWsTopic(`${camera.name}/${feature}/state`, listener),
        ),
      );
      return () => unsubscribe.forEach((stop) => stop());
    },
    [cameras],
  );
  const snapshot = useSyncExternalStore(subscribe, () =>
    cameras
      .map((camera) => {
        const enabled = (
          feature: (typeof features)[number],
          fallback: boolean,
        ) => {
          const state = getWsTopicValue(`${camera.name}/${feature}/state`);
          return state === "ON" || (state !== "OFF" && fallback);
        };
        if (!enabled("enabled", camera.enabled)) return "00";
        return `${enabled("recordings", camera.record.enabled) ? "0" : "1"}${enabled("motion", camera.motion.enabled !== false) ? "0" : "1"}`;
      })
      .join(""),
  );
  return useMemo(
    () =>
      cameras.map((_, index) => ({
        recordOff: snapshot[index * 2] === "1",
        motionOff: snapshot[index * 2 + 1] === "1",
      })),
    [cameras, snapshot],
  );
}
