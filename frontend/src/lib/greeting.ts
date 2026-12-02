export type GreetingPeriod = 'Good Morning' | 'Good Afternoon' | 'Good Evening' | 'Hello';

const GREETING_BOUNDARY_HOURS = [5, 12, 17, 21] as const;

interface ZonedTimeParts {
  hour: number;
  minute: number;
  second: number;
  millisecond: number;
}

/** Extracts hour/minute/second/millisecond in the configured timezone, or browser local time. */
export function getLocalTimeParts(date: Date, timeZone?: string): ZonedTimeParts {
  const millisecond = date.getMilliseconds();
  if (timeZone && timeZone.trim()) {
    try {
      const parts = new Intl.DateTimeFormat('en-US', {
        timeZone: timeZone.trim(),
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
        hourCycle: 'h23',
      }).formatToParts(date);
      const getPart = (type: string) => Number(parts.find((p) => p.type === type)?.value ?? 0);
      const rawHour = getPart('hour');
      return {
        hour: rawHour === 24 ? 0 : rawHour,
        minute: getPart('minute'),
        second: getPart('second'),
        millisecond,
      };
    } catch {
      // Fall back to browser local timezone if configured timezone is invalid.
    }
  }
  return {
    hour: date.getHours(),
    minute: date.getMinutes(),
    second: date.getSeconds(),
    millisecond,
  };
}

/** Returns the greeting label matching the user's local hour of day. */
export function getGreetingForDate(date: Date, timeZone?: string): GreetingPeriod {
  const { hour } = getLocalTimeParts(date, timeZone);
  if (hour >= 5 && hour < 12) return 'Good Morning';
  if (hour >= 12 && hour < 17) return 'Good Afternoon';
  if (hour >= 17 && hour < 21) return 'Good Evening';
  return 'Hello';
}

/** Computes milliseconds until the next greeting boundary (05:00, 12:00, 17:00, or 21:00). */
export function getMsUntilNextGreetingBoundary(date: Date, timeZone?: string): number {
  const { hour, minute, second, millisecond } = getLocalTimeParts(date, timeZone);
  const nextBoundary = GREETING_BOUNDARY_HOURS.find((h) => h > hour) ?? GREETING_BOUNDARY_HOURS[0] + 24;
  const elapsedInHourMs = (minute * 60 + second) * 1000 + millisecond;
  const ms = (nextBoundary - hour) * 3_600_000 - elapsedInHourMs;
  return Math.max(1, ms);
}

/** Extracts the user's first name cleanly from their full profile name. */
export function getFirstName(fullName?: string | null): string {
  const trimmed = (fullName ?? '').trim();
  if (!trimmed) return 'there';
  return trimmed.split(/\s+/)[0] || 'there';
}
