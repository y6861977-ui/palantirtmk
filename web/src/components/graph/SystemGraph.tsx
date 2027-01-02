import { useGraphTime } from "@/hooks/use-graph-time";
import { FrigateConfig } from "@/types/frigateConfig";
import { GraphSeries, Threshold } from "@/types/graph";
import { graphValues } from "@/utils/graphUtil";
import { useCallback, useMemo } from "react";
import { isMobileOnly } from "react-device-detect";
import useSWR from "swr";
import { TimeChart } from "./TimeChart";

// fewer values leave room at the left, so a few bars do not fill the graph
const MIN_BARS = 30;

type ThresholdBarGraphProps = {
  name?: string;
  unit: string;
  threshold: Threshold;
  updateTimes: number[];
  data: GraphSeries;
};
export function ThresholdBarGraph({
  name,
  unit,
  threshold,
  updateTimes,
  data,
}: ThresholdBarGraphProps) {
  const displayName = name || data[0]?.name || "";
  const { data: config } = useSWR<FrigateConfig>("config", {
    revalidateOnFocus: false,
  });

  const lastValue = useMemo(
    () => data[0].data[data[0].data.length - 1]?.y ?? 0,
    [data],
  );

  const yMax = useMemo(() => {
    if (unit != "%") {
      return undefined;
    }

    const known = graphValues(data[0]).filter((value) => value != null);
    return Math.max(threshold.warning, ...known);
  }, [data, threshold, unit]);

  const formatTime = useGraphTime(config, "HourMinute");
  const formatPosition = useCallback(
    (position: number) => {
      const timeOffset = position < 0 ? 5 * Math.abs(position) : 0;
      return formatTime(updateTimes[Math.max(1, position) - 1] - timeOffset);
    },
    [formatTime, updateTimes],
  );
  const formatValue = useCallback((value: number) => `${value}${unit}`, [unit]);

  const colorOf = useCallback(
    (value: number) => {
      if (value >= threshold.error) {
        return "#FA5252";
      } else if (value >= threshold.warning) {
        return "#FF9966";
      } else {
        return "#217930";
      }
    },
    [threshold],
  );

  const { positions, series } = useMemo(() => {
    const count = data[0].data.length;
    const padding = Array.from(
      { length: Math.max(0, MIN_BARS - count) },
      (_, index) => count + index - MIN_BARS,
    );

    return {
      positions: [...padding, ...data[0].data.map(({ x }) => x)],
      series: [
        {
          name: data[0].name ?? displayName,
          color: colorOf,
          values: [...padding.map(() => 0), ...graphValues(data[0])],
        },
      ],
    };
  }, [data, displayName, colorOf]);

  return (
    <div className="flex w-full flex-col">
      <div className="flex items-center gap-1">
        <div className="text-xs text-secondary-foreground">{displayName}</div>
        <div className="text-xs text-primary">
          {lastValue}
          {unit}
        </div>
      </div>
      <TimeChart
        kind="bar"
        label={displayName}
        positions={positions}
        series={series}
        ticks={isMobileOnly ? 2 : 3}
        height={130}
        max={yMax}
        formatPosition={formatPosition}
        formatValue={formatValue}
      />
    </div>
  );
}
