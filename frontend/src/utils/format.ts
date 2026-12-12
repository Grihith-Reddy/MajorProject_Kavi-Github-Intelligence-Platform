export function formatLineRange(start?: number | null, end?: number | null) {
  if (!start && !end) return 'Lines unknown'
  if (start && !end) return `Line ${start}`
  if (!start && end) return `Up to line ${end}`
  if (start === end) return `Line ${start}`
  return `Lines ${start}-${end}`
}

export function formatAsOf(value: string): string {
  const parsed = Date.parse(`${value}T12:00:00Z`)
  return Number.isFinite(parsed)
    ? new Date(parsed).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })
    : value
}

/** "1 commit", "3 commits"; pass the plural when it is not just word + "s". */
export function plural(count: number, word: string, pluralWord = `${word}s`): string {
  return `${count} ${count === 1 ? word : pluralWord}`
}

const toTime = (value?: string | number | null): number =>
  typeof value === 'number' ? value : value ? Date.parse(value) : NaN

/** Day-level age: "today", "yesterday", "3 days ago", "2 months ago", "1 year ago", "1.5 years ago". */
export function daysAgo(value?: string | number | null): string {
  const then = toTime(value)
  if (!then || !Number.isFinite(then)) return 'unknown'
  const days = Math.max(0, Math.round((Date.now() - then) / 86_400_000))
  if (days < 1) return 'today'
  if (days === 1) return 'yesterday'
  if (days < 31) return `${plural(days, 'day')} ago`
  const months = Math.round(days / 30)
  if (months < 12) return `${plural(months, 'month')} ago`
  const years = days / 365
  return years < 1.05 ? '1 year ago' : `${years.toFixed(1)} years ago`
}

/** Compact age for lists: "just now", "5m ago", "3h ago", "2d ago", then the date. */
export function shortTimeAgo(value?: string | number | null): string {
  const then = toTime(value)
  if (!then || !Number.isFinite(then)) return ''
  const minutes = Math.round((Date.now() - then) / 60000)
  if (minutes < 1) return 'just now'
  if (minutes < 60) return `${minutes}m ago`
  const hours = Math.round(minutes / 60)
  if (hours < 24) return `${hours}h ago`
  const days = Math.round(hours / 24)
  if (days < 30) return `${days}d ago`
  return new Date(then).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

/** A calendar date such as "12 Mar 2026"; empty when unknown. */
export function formatDay(value?: string | number | null): string {
  const then = toTime(value)
  return then && Number.isFinite(then) ? new Date(then).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' }) : ''
}
