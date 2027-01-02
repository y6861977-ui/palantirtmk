import { useCallback, useMemo } from "react";
import { useTranslation } from "react-i18next";
import { useDateLocale } from "@/hooks/use-date-locale";
import { useTimeFormat } from "@/hooks/use-date-utils";
import { FrigateConfig } from "@/types/frigateConfig";
import { formatUnixTimestampToDateTime } from "@/utils/dateUtil";

/** Formats unix timestamps for the time axis and the tooltip of a graph. */
export function useGraphTime(
  config: FrigateConfig | undefined,
  format: "HourMinute" | "HourMinuteSecond",
) {
  const locale = useDateLocale();
  const { t } = useTranslation(["common"]);
  const timeFormat = useTimeFormat(config);
  const dateFormat = useMemo(
    () =>
      format == "HourMinute"
        ? t(`time.formattedTimestampHourMinute.${timeFormat}`, { ns: "common" })
        : t(`time.formattedTimestampHourMinuteSecond.${timeFormat}`, {
            ns: "common",
          }),
    [t, format, timeFormat],
  );

  return useCallback(
    (timestamp: number | undefined) =>
      timestamp == undefined || isNaN(timestamp)
        ? ""
        : formatUnixTimestampToDateTime(timestamp, {
            timezone: config?.ui.timezone,
            date_format: dateFormat,
            locale,
          }),
    [config?.ui.timezone, dateFormat, locale],
  );
}
