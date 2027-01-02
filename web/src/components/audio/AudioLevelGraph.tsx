import { useEffect, useMemo, useState, useCallback } from "react";
import { MdCircle } from "react-icons/md";
import { useWs } from "@/api/ws";
import useSWR from "swr";
import { FrigateConfig } from "@/types/frigateConfig";
import { useGraphTime } from "@/hooks/use-graph-time";
import { TimeChart } from "@/components/graph/TimeChart";
import { isMobileOnly } from "react-device-detect";

const GRAPH_COLORS = ["#3b82f6", "#ef4444"]; // RMS, dBFS

const formatValue = (value: number) => value.toFixed(1);
const formatAxis = (value: number) => Math.round(value).toString();

interface AudioLevelGraphProps {
  cameraName: string;
}

export function AudioLevelGraph({ cameraName }: AudioLevelGraphProps) {
  const [audioData, setAudioData] = useState<
    { timestamp: number; rms: number; dBFS: number }[]
  >([]);
  const [maxDataPoints] = useState(50);

  // config for time formatting
  const { data: config } = useSWR<FrigateConfig>("config", {
    revalidateOnFocus: false,
  });

  const {
    value: { payload: audioRms },
  } = useWs(`${cameraName}/audio/rms`, "");
  const {
    value: { payload: audioDBFS },
  } = useWs(`${cameraName}/audio/dBFS`, "");

  useEffect(() => {
    if (typeof audioRms === "number") {
      const now = Date.now();
      setAudioData((prev) => {
        const next = [
          ...prev,
          {
            timestamp: now,
            rms: audioRms,
            dBFS: typeof audioDBFS === "number" ? audioDBFS : 0,
          },
        ];
        return next.slice(-maxDataPoints);
      });
    }
  }, [audioRms, audioDBFS, maxDataPoints]);

  const positions = useMemo(
    () => audioData.map((point) => point.timestamp),
    [audioData],
  );
  const series = useMemo(
    () => [
      {
        name: "RMS",
        color: GRAPH_COLORS[0],
        values: audioData.map((point) => point.rms),
      },
      {
        name: "dBFS",
        color: GRAPH_COLORS[1],
        values: audioData.map((point) => point.dBFS),
      },
    ],
    [audioData],
  );

  const lastValues = useMemo(() => {
    if (!audioData.length) return undefined;
    const last = audioData[audioData.length - 1];
    return [last.rms, last.dBFS];
  }, [audioData]);

  const formatTime = useGraphTime(config, "HourMinuteSecond");
  const formatPosition = useCallback(
    (timestamp: number) => formatTime(Math.round(timestamp / 1000)),
    [formatTime],
  );

  return (
    <div className="my-4 flex flex-col">
      {lastValues && (
        <div className="mb-2 flex flex-wrap items-center gap-2.5">
          {["RMS", "dBFS"].map((label, idx) => (
            <div key={label} className="flex items-center gap-1">
              <MdCircle
                className="size-2"
                style={{ color: GRAPH_COLORS[idx] }}
              />
              <div className="text-xs text-secondary-foreground">{label}</div>
              <div className="text-xs text-primary">
                {lastValues[idx].toFixed(1)}
              </div>
            </div>
          ))}
        </div>
      )}
      <TimeChart
        kind="line"
        label="RMS, dBFS"
        positions={positions}
        series={series}
        ticks={isMobileOnly ? 2 : 4}
        height={{ ratio: 1.618 }}
        grid
        formatPosition={formatPosition}
        formatValue={formatValue}
        formatAxis={formatAxis}
      />
    </div>
  );
}
