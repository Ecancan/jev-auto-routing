import type { ReactNode } from 'react'

interface MetricCardProps {
  label: string
  value: string
  sub?: ReactNode
  accent?: boolean
}

export function MetricCard({ label, value, sub, accent }: MetricCardProps) {
  return (
    <div className="metric-card">
      <div className="metric-card__label">{label}</div>
      <div className={accent ? 'metric-card__value metric-card__value--accent' : 'metric-card__value'}>
        {value}
      </div>
      {sub ? <div className="metric-card__sub">{sub}</div> : null}
    </div>
  )
}
