import {
  useCallback,
  useEffect,
  useMemo,
  useState,
  useSyncExternalStore,
} from "react";
import { getWsTopicValue, subscribeWsTopic } from "@/api/ws";
import { CameraConfig, FrigateConfig } from "@/types/frigateConfig";
import { isCameraOffline } from "./use-camera-activity";
import { useAutoFrigateStats } from "./use-stats";
import useSWR from "swr";

/** Capture status reported by the server, not browser playback health. */
export type CameraStatus = "working" | "offline" | "off" | "unknown" | "stale";

/** Live status of each given camera, in the same order. */
export function useCameraStatuses(cameras: CameraConfig[]): CameraStatus[] {
  const stats = useAutoFrigateStats();
  const { data: config } = useSWR<FrigateConfig>("config");
  const [now, setNow] = useState(() => performance.now());
  const updated = stats?.service?.last_updated;
  const [receipt, setReceipt] = useState<{
    updated: number;
    at: number;
  }>();
  // Server timestamps identify new samples; never compare them with the
  // browser's wall clock, which may be wrong on an offline installation.
  useEffect(() => {
    setReceipt(updated ? { updated, at: performance.now() } : undefined);
  }, [updated]);
  // One timer for the dashboard, not one per tile. Recheck immediately when
  // returning to a suspended tab, where interval callbacks may have stopped.
  useEffect(() => {
    const update = () => setNow(performance.now());
    const timer = window.setInterval(update, 5000);
    document.addEventListener("visibilitychange", update);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", update);
    };
  }, []);
  const maxAge = Math.max(60, (config?.mqtt?.stats_interval ?? 60) * 3);
  const fresh = Boolean(
    updated &&
    (!receipt ||
      receipt.updated !== updated ||
      now - receipt.at <= maxAge * 1000),
  );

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
        getWsTopicValue(`${camera.name}/enabled/state`) === "OFF"
          ? "1"
          : getWsTopicValue(`${camera.name}/enabled/state`) === "ON"
            ? "0"
            : camera.enabled
              ? "0"
              : "1",
      )
      .join(""),
  );

  return useMemo(
    () =>
      cameras.map((camera, index) => {
        if (switchedOff[index] === "1") {
          return "off";
        }
        // Keep a reported outage visible even if later samples stop arriving.
        if (isCameraOffline(stats, camera.name)) {
          return "offline";
        }
        if (!fresh) {
          return updated ? "stale" : "unknown";
        }
        return (stats?.cameras?.[camera.name]?.camera_fps ?? 0) > 0
          ? "working"
          : "unknown";
      }),
    [cameras, stats, switchedOff, fresh, updated],
  );
}
