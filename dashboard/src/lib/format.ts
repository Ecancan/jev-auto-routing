// One locale and one number shape for the whole panel.

const numberFormatter = new Intl.NumberFormat('en-US')
const compactFormatter = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 1 })

export function formatNumber(value: number | null | undefined): string {
  return numberFormatter.format(Number(value || 0))
}

export function formatCompact(value: number | null | undefined): string {
  const n = Number(value || 0)
  return Math.abs(n) < 10_000 ? numberFormatter.format(n) : compactFormatter.format(n)
}

/** USD with cents; small reported costs keep up to six decimals so they never read as $0.00. */
export function formatUsd(value: number | null | undefined, maxDigits = 6): string {
  const n = Number(value || 0)
  const digits = n !== 0 && Math.abs(n) < 0.01 ? maxDigits : 2
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: 2,
    maximumFractionDigits: Math.max(2, digits),
  }).format(n)
}

export function formatPercent(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  return `${value.toFixed(digits)}%`
}

export function formatTimestamp(ts: number): string {
  return new Date(ts * 1000).toLocaleString('en-US', {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })
}

export function formatClock(date: Date): string {
  return date.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })
}

export function formatRelative(ts: number, now = Date.now()): string {
  const seconds = Math.round(now / 1000 - ts)
  const future = seconds < 0
  const s = Math.abs(seconds)
  let text: string
  if (s < 45) text = 'just now'
  else if (s < 3600) text = `${Math.round(s / 60)} min`
  else if (s < 86400) text = `${Math.round(s / 3600)} h`
  else text = `${Math.round(s / 86400)} d`
  if (text === 'just now') return text
  return future ? `in ${text}` : `${text} ago`
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return '—'
  if (seconds < 90) return `${Math.round(seconds)} s`
  if (seconds < 5400) return `${Math.round(seconds / 60)} min`
  if (seconds < 172800) return `${Math.round(seconds / 3600)} h`
  return `${Math.round(seconds / 86400)} d`
}

export function plural(count: number, noun: string): string {
  return `${formatNumber(count)} ${noun}${count === 1 ? '' : 's'}`
}

export function formatDayLabel(isoDay: string): string {
  // isoDay is "YYYY-MM-DD" from the server's localtime date().
  const [year, month, day] = isoDay.split('-').map(Number)
  return new Date(year, (month ?? 1) - 1, day ?? 1).toLocaleDateString('en-US', {
    day: 'numeric',
    month: 'short',
  })
}

export function isoDay(date: Date): string {
  return [date.getFullYear(), String(date.getMonth() + 1).padStart(2, '0'), String(date.getDate()).padStart(2, '0')].join('-')
}
