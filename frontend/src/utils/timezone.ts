/**
 * Timezone utility for the Legal Document Review frontend.
 *
 * The backend returns UTC ISO-8601 timestamps. These helpers display them in
 * UTC+7 (Asia/Jakarta) and convert UTC+7 date inputs back to UTC for the API.
 * Uses date-fns-tz v3 (formatInTimeZone / fromZonedTime).
 */

import { formatInTimeZone, fromZonedTime } from "date-fns-tz";

/** Display timezone (UTC+7). */
export const DISPLAY_TIMEZONE = "Asia/Jakarta";

function parseIso(isoString: string | null | undefined): Date | null {
  if (!isoString) return null;
  const date = new Date(isoString);
  return Number.isNaN(date.getTime()) ? null : date;
}

function formatIso(isoString: string | null | undefined, pattern: string): string {
  const date = parseIso(isoString);
  return date ? formatInTimeZone(date, DISPLAY_TIMEZONE, pattern) : "-";
}

/** "15 Jan 2024, 17:30:45" in UTC+7, or "-" when empty/invalid. */
export function formatUtcToDisplay(isoString: string | null | undefined): string {
  return formatIso(isoString, "dd MMM yyyy, HH:mm:ss");
}

/** "2024-01-15 17:30:45" (YYYY-MM-DD HH:mm:ss) in UTC+7, or "-" when empty/invalid. */
export function formatUtcToDisplayDateTime(isoString: string | null | undefined): string {
  return formatIso(isoString, "yyyy-MM-dd HH:mm:ss");
}

/** "15 Jan 2024" in UTC+7, or "-" when empty/invalid. */
export function formatUtcToDisplayDate(isoString: string | null | undefined): string {
  return formatIso(isoString, "dd MMM yyyy");
}

/** "17:30:45" in UTC+7, or "-" when empty/invalid. */
export function formatUtcToDisplayTime(isoString: string | null | undefined): string {
  return formatIso(isoString, "HH:mm:ss");
}

/** "YYYY-MM-DD" in UTC+7 for date inputs, or null when empty/invalid. */
export function formatIsoToDateInput(isoString: string | null | undefined): string | null {
  const date = parseIso(isoString);
  return date ? formatInTimeZone(date, DISPLAY_TIMEZONE, "yyyy-MM-dd") : null;
}

/**
 * Convert a "YYYY-MM-DD" date input (midnight in UTC+7) to a UTC ISO string,
 * e.g. "2024-01-15" -> "2024-01-14T17:00:00.000Z". Null when empty/invalid.
 */
export function parseLocalDateToUtcIso(dateString: string | null | undefined): string | null {
  if (!dateString || !/^\d{4}-\d{2}-\d{2}$/.test(dateString)) return null;
  const date = fromZonedTime(`${dateString}T00:00:00`, DISPLAY_TIMEZONE);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}
