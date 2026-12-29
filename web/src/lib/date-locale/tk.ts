import { enUS, Locale } from "date-fns/locale";

/**
 * Turkmen locale for date-fns, which does not ship one.
 * Names and formats follow Unicode CLDR. `match` is only used for parsing
 * month and day names, which the interface never does, so it stays English.
 */

type Width = "narrow" | "short" | "abbreviated" | "wide" | "any";

const MONTHS = [
  "ýanwar",
  "fewral",
  "mart",
  "aprel",
  "maý",
  "iýun",
  "iýul",
  "awgust",
  "sentýabr",
  "oktýabr",
  "noýabr",
  "dekabr",
];
const MONTHS_SHORT = [
  "ýan",
  "few",
  "mart",
  "apr",
  "maý",
  "iýun",
  "iýul",
  "awg",
  "sen",
  "okt",
  "noý",
  "dek",
];
const DAYS: Record<Width, string[]> = {
  narrow: ["Ý", "D", "S", "Ç", "P", "A", "Ş"],
  short: ["ýb", "db", "sb", "çb", "pb", "an", "şb"],
  abbreviated: ["ýek", "duş", "siş", "çar", "pen", "ann", "şen"],
  wide: [
    "ýekşenbe",
    "duşenbe",
    "sişenbe",
    "çarşenbe",
    "penşenbe",
    "anna",
    "şenbe",
  ],
  any: [],
};

const capitalize = (text: string) =>
  text.charAt(0).toLocaleUpperCase("en") + text.slice(1);

// "12 dekabr" inside a date, "Dekabr" when the name stands alone
const inContext = (name: string, context?: string) =>
  context === "formatting" ? name : capitalize(name);

const DISTANCES: Record<string, string> = {
  lessThanXSeconds: "{{count}} sekuntdan az",
  xSeconds: "{{count}} sekunt",
  halfAMinute: "ýarym minut",
  lessThanXMinutes: "{{count}} minutdan az",
  xMinutes: "{{count}} minut",
  aboutXHours: "takmynan {{count}} sagat",
  xHours: "{{count}} sagat",
  xDays: "{{count}} gün",
  aboutXWeeks: "takmynan {{count}} hepde",
  xWeeks: "{{count}} hepde",
  aboutXMonths: "takmynan {{count}} aý",
  xMonths: "{{count}} aý",
  aboutXYears: "takmynan {{count}} ýyl",
  xYears: "{{count}} ýyl",
  overXYears: "{{count}} ýyldan gowrak",
  almostXYears: "{{count}} ýyla golaý",
};

const RELATIVE: Record<string, string> = {
  lastWeek: "'geçen' eeee, p",
  yesterday: "'düýn', p",
  today: "'şu gün', p",
  tomorrow: "'ertir', p",
  nextWeek: "'indiki' eeee, p",
  other: "P",
};

const DATE_FORMATS: Record<string, string> = {
  full: "d MMMM yyyy, EEEE",
  long: "d MMMM yyyy",
  medium: "d MMM yyyy",
  short: "dd.MM.yyyy",
};
const TIME_FORMATS: Record<string, string> = {
  full: "HH:mm:ss zzzz",
  long: "HH:mm:ss z",
  medium: "HH:mm:ss",
  short: "HH:mm",
};

export const tk: Locale = {
  code: "tk",
  formatDistance: (token, count, options) => {
    const distance = DISTANCES[token].replace("{{count}}", `${count}`);

    if (!options?.addSuffix) return distance;

    return options.comparison && options.comparison > 0
      ? `${distance} soň`
      : `${distance} öň`;
  },
  formatRelative: (token) => RELATIVE[token],
  formatLong: {
    date: ({ width } = {}) => DATE_FORMATS[width ?? "full"],
    time: ({ width } = {}) => TIME_FORMATS[width ?? "full"],
    dateTime: () => "{{date}} {{time}}",
  },
  localize: {
    ordinalNumber: (value) => `${value}`,
    era: (value) => (value === 1 ? "b.e." : "b.e.öň"),
    quarter: (value) => `${value}-nji çärýek`,
    month: (value, options) => {
      if (options?.width === "narrow") {
        return MONTHS[value].charAt(0).toLocaleUpperCase("en");
      }
      const names = options?.width === "abbreviated" ? MONTHS_SHORT : MONTHS;
      return inContext(names[value], options?.context);
    },
    day: (value, options) => {
      const width = (options?.width ?? "wide") as Width;
      return inContext(DAYS[width][value], options?.context);
    },
    // Latin markers: formatUnixTimestampToDateTime replaces them with time.am / time.pm
    dayPeriod: (value) =>
      value === "am" || value === "midnight" || value === "morning"
        ? "am"
        : "pm",
  },
  match: enUS.match,
  options: { weekStartsOn: 1, firstWeekContainsDate: 1 },
};
