import { useGraphTime } from "@/hooks/use-graph-time";
import { FrigateConfig } from "@/types/frigateConfig";
import { GraphSeries } from "@/types/graph";
import { alignSeries } from "@/utils/graphUtil";
import { useCallback, useMemo } from "react";
import { isMobileOnly } from "react-device-detect";
import { useTranslation } from "react-i18next";
import { MdCircle } from "react-icons/md";
import useSWR from "swr";
import { TimeChart } from "./TimeChart";

const GRAPH_COLORS = ["#5C7CFA", "#ED5CFA", "#FAD75C"];

type StatsLineChartProps = {
  label: string;
  unit: string;
  updateTimes: number[];
  /** The number of the first update in the data. */
  firstUpdate: number;
  data: GraphSeries;
};
function StatsLineChart({
  label,
  unit,
  updateTimes,
  firstUpdate,
  data,
}: StatsLineChartProps) {
  const { data: config } = useSWR<FrigateConfig>("config", {
    revalidateOnFocus: false,
  });
  const formatTime = useGraphTime(config, "HourMinute");
  const formatPosition = useCallback(
    (position: number) => formatTime(updateTimes[position - firstUpdate]),
    [formatTime, updateTimes, firstUpdate],
  );
  const formatValue = useCallback((value: number) => `${value}${unit}`, [unit]);

  const { positions, series } = useMemo(() => {
    const { positions, values } = alignSeries(data);
    return {
      positions,
      series: data.map(({ name }, index) => ({
        name: name ?? "",
        color: GRAPH_COLORS[index],
        values: values[index],
      })),
    };
  }, [data]);

  return (
    <TimeChart
      kind="line"
      label={label}
      positions={positions}
      series={series}
      ticks={isMobileOnly ? 2 : 3}
      height={130}
      formatPosition={formatPosition}
      formatValue={formatValue}
    />
  );
}

type CameraLineGraphProps = {
  unit: string;
  dataLabels: string[];
  updateTimes: number[];
  data: GraphSeries;
};
export function CameraLineGraph({
  unit,
  dataLabels,
  updateTimes,
  data,
}: CameraLineGraphProps) {
  const { t } = useTranslation(["views/system", "common"]);

  const lastValues = useMemo(() => {
    if (!dataLabels || !data || data.length == 0) {
      return undefined;
    }

    return dataLabels.map(
      (_, labelIdx) =>
        data[labelIdx].data[data[labelIdx].data.length - 1]?.y ?? 0,
    );
  }, [data, dataLabels]);

  return (
    <div className="flex w-full flex-col">
      {lastValues && (
        <div className="flex flex-wrap items-center gap-2.5">
          {dataLabels.map((label, labelIdx) => (
            <div key={label} className="flex items-center gap-1">
              <MdCircle
                className="size-2"
                style={{ color: GRAPH_COLORS[labelIdx] }}
              />
              <div className="text-xs text-secondary-foreground">
                {t("cameras.label." + label)}
              </div>
              <div className="text-xs text-primary">
                {lastValues[labelIdx]}
                {unit}
              </div>
            </div>
          ))}
        </div>
      )}
      <StatsLineChart
        label={data.map(({ name }) => name).join(", ")}
        unit={unit}
        updateTimes={updateTimes}
        firstUpdate={0}
        data={data}
      />
    </div>
  );
}

type EventsPerSecondLineGraphProps = {
  unit: string;
  name: string;
  updateTimes: number[];
  data: GraphSeries;
};
export function EventsPerSecondsLineGraph({
  unit,
  name,
  updateTimes,
  data,
}: EventsPerSecondLineGraphProps) {
  const lastValue = useMemo(
    () => data[0].data[data[0].data.length - 1]?.y ?? 0,
    [data],
  );

  return (
    <div className="flex w-full flex-col">
      <div className="flex items-center gap-1">
        <div className="text-xs text-secondary-foreground">{name}</div>
        <div className="text-xs text-primary">
          {lastValue}
          {unit}
        </div>
      </div>
      <StatsLineChart
        label={name}
        unit={unit}
        updateTimes={updateTimes}
        firstUpdate={1}
        data={data}
      />
    </div>
  );
}
