// Centralised formatting so every table/card uses one locale and one number
// shape (unslop: "one format across the screen").

const numberFormatter = new Intl.NumberFormat('en-US')
const usdFormatter = new Intl.NumberFormat('en-US', {
  style: 'currency',
  currency: 'USD',
  minimumFractionDigits: 2,
  maximumFractionDigits: 6,
})

export function formatNumber(value: number | null | undefined): string {
  return numberFormatter.format(Number(value || 0))
}

export function formatUsd(value: number | null | undefined): string {
  return usdFormatter.format(Number(value || 0))
}

export function formatTimestamp(ts: number): string {
  return new Date(ts * 1000).toLocaleString('en-US', {
    dateStyle: 'medium',
    timeStyle: 'short',
  })
}

export function formatClock(date: Date): string {
  return date.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', second: '2-digit' })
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
