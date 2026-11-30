import { useMemo, useState } from 'react'
import type { DailyRow } from '../api/types'
import { formatDayLabel, formatUsd, isoDay } from '../lib/format'

interface SpendChartProps {
  daily: DailyRow[]
  days?: number
}

const WIDTH = 640
const HEIGHT = 160
const PAD_X = 4
const PAD_TOP = 10
const PAD_BOTTOM = 4

/**
 * Hand-rolled SVG area chart: the one "moment" on this screen, so it is the
 * only place color beyond the quiet chrome accent shows up. Always labelled
 * as a lower bound, since unreported costs (e.g. subscription calls) are
 * excluded from the series.
 */
export function SpendChart({ daily, days = 30 }: SpendChartProps) {
  // Reading the current date is an impure call: a `useState` lazy initializer
  // runs exactly once (on mount), so "today" stays fixed for the component's
  // lifetime instead of silently drifting if a later render happens to cross
  // midnight mid-session. A fresh mount (e.g. a page reload) picks up the
  // real current day again.
  const [today] = useState(() => new Date())
  const series = useMemo(() => {
    const byDay = new Map(daily.map((row) => [row.day, row.known_cost]))
    const start = new Date(today)
    start.setDate(start.getDate() - (days - 1))
    const points: { day: string; cost: number }[] = []
    for (let i = 0; i < days; i += 1) {
      const d = new Date(start)
      d.setDate(start.getDate() + i)
      const key = isoDay(d)
      points.push({ day: key, cost: Number(byDay.get(key) || 0) })
    }
    return points
  }, [daily, days, today])

  const peak = Math.max(...series.map((p) => p.cost), 0)
  const total = series.reduce((sum, p) => sum + p.cost, 0)

  if (peak === 0) {
    return (
      <div className="spend-chart spend-chart--empty" role="img" aria-label="No reported spend in this period">
        No reported spend in this period.
      </div>
    )
  }

  const stepX = (WIDTH - PAD_X * 2) / (series.length - 1 || 1)
  const plotHeight = HEIGHT - PAD_TOP - PAD_BOTTOM
  const coords = series.map((p, i) => {
    const x = PAD_X + i * stepX
    const y = PAD_TOP + plotHeight - (p.cost / peak) * plotHeight
    return { x, y, ...p }
  })
  const linePath = coords.map((c, i) => `${i === 0 ? 'M' : 'L'}${c.x.toFixed(2)},${c.y.toFixed(2)}`).join(' ')
  const areaPath = `${linePath} L${coords[coords.length - 1].x.toFixed(2)},${HEIGHT - PAD_BOTTOM} L${coords[0].x.toFixed(2)},${HEIGHT - PAD_BOTTOM} Z`

  return (
    <div className="spend-chart">
      <svg
        viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
        preserveAspectRatio="none"
        className="spend-chart__svg"
        role="img"
        aria-label={`Reported spend over the last ${days} days, totalling ${formatUsd(total)}, a lower bound`}
      >
        <defs>
          <linearGradient id="spend-fill" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="var(--accent)" stopOpacity="0.28" />
            <stop offset="100%" stopColor="var(--accent)" stopOpacity="0" />
          </linearGradient>
        </defs>
        <path d={areaPath} fill="url(#spend-fill)" stroke="none" />
        <path d={linePath} fill="none" stroke="var(--accent)" strokeWidth="1.5" strokeLinejoin="round" />
        {coords.map((c) => (
          <circle key={c.day} cx={c.x} cy={c.y} r={c.cost ? 2 : 0} fill="var(--accent)">
            <title>
              {formatDayLabel(c.day)} · {formatUsd(c.cost)}
            </title>
          </circle>
        ))}
      </svg>
      <div className="spend-chart__axis">
        <span>{formatDayLabel(series[0].day)}</span>
        <span>{formatDayLabel(series[series.length - 1].day)}</span>
      </div>
      <p className="spend-chart__caption">
        <span className="dot-swatch" aria-hidden="true" /> Reported cost · {formatUsd(total)} total ·{' '}
        <strong>lower bound</strong> (unreported subscription calls are excluded)
      </p>
    </div>
  )
}
