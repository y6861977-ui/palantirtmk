import { GraphSeries } from "@/types/graph";

/** The values as numbers, with null for texts like "-" that are none. */
export function graphValues(series: GraphSeries[number]): (number | null)[] {
  return series.data.map(({ y }) => {
    const value = typeof y == "number" ? y : parseFloat(y);
    return Number.isFinite(value) ? value : null;
  });
}

/** One list of positions for all series, with null where a series has no value. */
export function alignSeries(data: GraphSeries) {
  const positions = [
    ...new Set(data.flatMap((series) => series.data.map(({ x }) => x))),
  ].sort((a, b) => a - b);

  return {
    positions,
    values: data.map((series) => {
      const values = graphValues(series);
      const byPosition = new Map(
        series.data.map(({ x }, index) => [x, values[index]]),
      );
      return positions.map((x) => byPosition.get(x) ?? null);
    }),
  };
}
