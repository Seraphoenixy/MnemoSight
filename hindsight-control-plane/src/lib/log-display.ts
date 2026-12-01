export function getLogPeriodOptions(t: (key: string) => string, firstDayKey: string) {
  return [
    { value: "1d", label: t(firstDayKey) },
    { value: "7d", label: t("periodLast7Days") },
    { value: "30d", label: t("periodLast30Days") },
  ];
}

export function formatDateTime(ts: string | null): string {
  if (!ts) return "—";
  const date = new Date(ts);
  return date.toLocaleString(undefined, {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

export function formatChartLabel(ts: string, trunc: string): string {
  const date = new Date(ts);
  if (trunc === "hour") {
    return date.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  }
  return date.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}
