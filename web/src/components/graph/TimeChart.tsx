import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import uPlot from "uplot";
import "uplot/dist/uPlot.min.css";

const AXIS_COLOR = "#6B6B6B";
const GRID_COLOR = "#374151";
const TOOLTIP_MARGIN = 8;

export type ChartSeries = {
  name: string;
  /** One color, or the color of each bar by its value. */
  color: string | ((value: number) => string);
  values: (number | null)[];
};

type TimeChartProps = {
  kind: "bar" | "line";
  /** Ascending positions of the values, e.g. their index or a timestamp. */
  positions: number[];
  series: ChartSeries[];
  label: string;
  /** Number of gaps between the labels of the time axis. */
  ticks: number;
  /** Fixed pixels, or the width divided by this number. */
  height: number | { ratio: number };
  /** Top of the value axis, by default a round number above the values. */
  max?: number;
  grid?: boolean;
  formatPosition: (position: number) => string;
  formatValue: (value: number) => string;
  formatAxis?: (value: number, max: number) => string;
};

/** Labels of the value axis: round numbers from below to above all values. */
function valueTicks(
  values: (number | null)[],
  gaps: number,
  max?: number,
): number[] {
  if (max != undefined && max > 0) {
    return [0, max / 2, max];
  }

  const known = values.filter((v) => v != null);
  const top = Math.max(0, ...known);
  const bottom = Math.min(0, ...known);

  if (top == bottom) {
    return [0, 1, 2];
  }

  const power = 10 ** Math.floor(Math.log10((top - bottom) / gaps));
  const step =
    [1, 2, 5, 10, 20]
      .map((s) => s * power)
      .find((s) => Math.ceil(top / s) - Math.floor(bottom / s) <= gaps) ??
    50 * power;
  const first = Math.floor(bottom / step);
  const last = Math.ceil(top / step);
  return Array.from({ length: last - first + 1 }, (_, i) => (first + i) * step);
}

function wholeNumbers(value: number, max: number) {
  // the middle of a small axis would round up to its top
  return max < 2 ? String(Number(value.toPrecision(2))) : `${Math.ceil(value)}`;
}

export function TimeChart({
  kind,
  positions,
  series,
  label,
  ticks,
  height,
  max,
  grid = false,
  formatPosition,
  formatValue,
  formatAxis = wholeNumbers,
}: TimeChartProps) {
  const holder = useRef<HTMLDivElement>(null);
  const tooltip = useRef<HTMLDivElement>(null);
  const chart = useRef<uPlot | null>(null);
  const [hovered, setHovered] = useState<number | null>(null);

  const data = useMemo<uPlot.AlignedData>(
    () => [positions, ...series.map((s) => s.values)],
    [positions, series],
  );

  // the chart reads these while it draws, so new values need no new chart
  const current = useRef({
    data,
    series,
    max,
    formatPosition,
    formatAxis,
  });
  useLayoutEffect(() => {
    current.current = { data, series, max, formatPosition, formatAxis };
  });

  const ratio = typeof height == "number" ? undefined : height.ratio;
  const fixedHeight = typeof height == "number" ? height : undefined;
  const seriesCount = series.length;

  useLayoutEffect(() => {
    const element = holder.current;

    if (!element) {
      return;
    }

    const size = () => ({
      width: element.clientWidth,
      height: fixedHeight ?? Math.round(element.clientWidth / (ratio ?? 1)),
    });
    const font = `11px ${getComputedStyle(element).fontFamily}`;
    const axis: uPlot.Axis = {
      font,
      stroke: AXIS_COLOR,
      ticks: { show: false },
      grid: { show: grid, stroke: GRID_COLOR, width: 1, dash: [3, 3] },
    };
    const colorOf = (index: number) => () => {
      const color = current.current.series[index].color;
      return typeof color == "string" ? color : color(0);
    };

    const valueLabels = () =>
      valueTicks(
        current.current.series.flatMap((s) => s.values),
        grid ? 5 : 2,
        current.current.max,
      );

    const create = () =>
      new uPlot(
        {
          ...size(),
          cursor: { show: false },
          legend: { show: false },
          padding: [grid ? 8 : 18, 24, 0, 0],
          scales: {
            x: {
              time: false,
              range: (_, low, high) => {
                const margin = kind == "bar" || low == high ? 0.5 : 0;
                return [low - margin, high + margin];
              },
            },
            y: {
              range: () => {
                const all = valueLabels();
                return [all[0], all[all.length - 1]];
              },
            },
          },
          axes: [
            {
              ...axis,
              size: 24,
              gap: 6,
              splits: (self) => {
                const all = self.data[0];
                const first = all[0] ?? 0;
                const last = all[all.length - 1] ?? 0;
                const splits = Array.from(
                  { length: ticks + 1 },
                  (_, i) => first + ((last - first) * i) / ticks,
                );
                return [...new Set(splits.map(Math.round))];
              },
              values: (_, splits) =>
                splits.map((value) => current.current.formatPosition(value)),
            },
            {
              ...axis,
              size: 40,
              gap: 8,
              splits: valueLabels,
              values: (_self, splits) =>
                splits.map((value) =>
                  current.current.formatAxis(value, splits[splits.length - 1]),
                ),
            },
          ],
          series: [
            {},
            ...Array.from({ length: seriesCount }, (_, index) =>
              kind == "line"
                ? {
                    stroke: colorOf(index),
                    width: 1,
                    // a single value has no line
                    points: {
                      show: (self: uPlot) => self.data[0].length == 1,
                    },
                  }
                : {
                    fill: colorOf(index),
                    width: 0,
                    points: { show: false },
                    paths: uPlot.paths.bars!({
                      // a gap of less than one pixel would not be drawn
                      size: [0.55, 60],
                      disp: {
                        fill: {
                          unit: 3,
                          values: (self: uPlot) => {
                            const color = current.current.series[index].color;
                            return Array.from(self.data[index + 1], (value) =>
                              typeof color == "string"
                                ? color
                                : color(value ?? 0),
                            );
                          },
                        },
                      },
                    }),
                  },
            ),
          ],
        },
        current.current.data,
        element,
      );

    // a hidden tab has no width, its chart is made when it is shown
    const fit = () => {
      if (element.clientWidth == 0) {
        return;
      }

      if (chart.current) {
        chart.current.setSize(size());
      } else {
        chart.current = create();
      }
    };

    fit();
    const observer = new ResizeObserver(fit);
    observer.observe(element);

    return () => {
      observer.disconnect();
      chart.current?.destroy();
      chart.current = null;
    };
  }, [kind, ticks, grid, ratio, fixedHeight, seriesCount]);

  // also when only the format of the time or the top of the axis changes
  useEffect(() => {
    chart.current?.setData(data);
  }, [data, max, formatPosition, formatAxis]);

  // tooltip

  const hide = useCallback(() => setHovered(null), []);

  const hover = useCallback((event: React.PointerEvent) => {
    const plot = chart.current;

    if (!plot || plot.data[0].length == 0) {
      return;
    }

    const box = plot.over.getBoundingClientRect();
    const left = Math.min(Math.max(event.clientX - box.left, 0), box.width);
    setHovered(plot.posToIdx(left));
  }, []);

  const isOpen = hovered != null && hovered < positions.length;

  // a finger leaves the chart when it is lifted, so its tooltip stays until
  // something else is touched
  useEffect(() => {
    if (!isOpen) {
      return;
    }

    const hideOutside = (event: PointerEvent) => {
      if (!holder.current?.contains(event.target as Node)) {
        hide();
      }
    };

    document.addEventListener("pointerdown", hideOutside);
    window.addEventListener("scroll", hide, true);
    return () => {
      document.removeEventListener("pointerdown", hideOutside);
      window.removeEventListener("scroll", hide, true);
    };
  }, [isOpen, hide]);

  const marker = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    const plot = chart.current;

    if (!isOpen || !plot || !marker.current || !tooltip.current) {
      return;
    }

    const box = plot.over.getBoundingClientRect();
    const parent = holder.current!.getBoundingClientRect();
    const x = plot.valToPos(positions[hovered], "x");

    marker.current.style.left = `${box.left - parent.left + x}px`;
    marker.current.style.top = `${box.top - parent.top}px`;
    marker.current.style.height = `${box.height}px`;
    marker.current
      .querySelectorAll<HTMLElement>("[data-point]")
      .forEach((point, index) => {
        const value = series[index].values[hovered];
        point.style.display = value == null ? "none" : "";
        point.style.top = `${plot.valToPos(value ?? 0, "y")}px`;
      });

    // below the plot, or above it at the lower edge of the window
    const tip = tooltip.current.getBoundingClientRect();
    const left = box.left + x - tip.width / 2;
    const below = box.bottom + TOOLTIP_MARGIN;
    const fitsBelow = below + tip.height + TOOLTIP_MARGIN < window.innerHeight;
    tooltip.current.style.left = `${Math.max(
      TOOLTIP_MARGIN,
      Math.min(left, window.innerWidth - tip.width - TOOLTIP_MARGIN),
    )}px`;
    tooltip.current.style.top = `${
      fitsBelow ? below : box.top - tip.height - TOOLTIP_MARGIN
    }px`;
  }, [isOpen, hovered, positions, series]);

  const dotColor = ({ color, values }: ChartSeries) =>
    typeof color == "string" ? color : color(values[hovered ?? 0] ?? 0);

  return (
    <div
      ref={holder}
      role="img"
      aria-label={label}
      data-testid="time-chart"
      className="relative w-full touch-pan-y select-none"
      style={{ height: fixedHeight, aspectRatio: ratio }}
      onPointerDown={hover}
      onPointerMove={hover}
      onPointerLeave={(event) => {
        if (event.pointerType == "mouse") {
          hide();
        }
      }}
      onPointerCancel={hide}
    >
      {isOpen && (
        <div
          ref={marker}
          className="pointer-events-none absolute z-10 border-l border-dashed border-muted-foreground"
        >
          {kind == "line" &&
            series.map((s) => (
              <div
                key={s.name}
                data-point
                className="absolute size-2 -translate-x-1/2 -translate-y-1/2 rounded-full"
                style={{ backgroundColor: dotColor(s) }}
              />
            ))}
        </div>
      )}
      {isOpen &&
        createPortal(
          <div
            ref={tooltip}
            role="tooltip"
            className="pointer-events-none fixed z-50 max-w-[calc(100vw-16px)] rounded-md border bg-popover px-3 py-2 text-xs text-popover-foreground shadow-md"
          >
            <div className="mb-1 text-muted-foreground">
              {formatPosition(positions[hovered])}
            </div>
            {series.map((s) => {
              const value = s.values[hovered];
              return (
                <div key={s.name} className="flex items-center gap-2">
                  <div
                    className="size-2 shrink-0 rounded-full"
                    style={{ backgroundColor: dotColor(s) }}
                  />
                  <div>{s.name}:</div>
                  <div className="font-semibold">
                    {value == null ? "–" : formatValue(value)}
                  </div>
                </div>
              );
            })}
          </div>,
          document.body,
        )}
    </div>
  );
}
