import { useMemo } from 'react'
import type { ModelBreakdownRow } from '../api/types'
import { formatNumber, formatUsd } from '../lib/format'

interface ModelBreakdownTableProps {
  models: ModelBreakdownRow[]
}

export function ModelBreakdownTable({ models }: ModelBreakdownTableProps) {
  const rows = useMemo(
    () =>
      models
        .filter((m) => m.kind === 'inference')
        .slice()
        .sort((a, b) => b.calls - a.calls),
    [models],
  )
  const max = Math.max(1, ...rows.map((r) => r.calls))

  if (rows.length === 0) {
    return <p className="empty-state">No routed calls yet.</p>
  }

  return (
    <ul className="model-breakdown" aria-label="Model breakdown by call count">
      {rows.map((row) => (
        <li key={`${row.provider}/${row.model}`} className="model-breakdown__row">
          <div className="model-breakdown__meta">
            <span className="model-breakdown__name" title={`${row.provider} / ${row.model}`}>
              {row.model}
            </span>
            <span className="model-breakdown__stats">
              {formatNumber(row.calls)} calls · {row.unknown_cost ? 'cost not reported' : formatUsd(row.known_cost)}
            </span>
          </div>
          <div className="model-breakdown__track">
            <div className="model-breakdown__fill" style={{ width: `${(row.calls / max) * 100}%` }} />
          </div>
        </li>
      ))}
    </ul>
  )
}
