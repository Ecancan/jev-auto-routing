import type { EvolutionRow } from '../api/types'
import { formatNumber } from '../lib/format'

interface EvolutionPanelProps {
  rows: EvolutionRow[]
}

function formatPercent(rate: number | null): string {
  if (rate === null) return 'no verdicts yet'
  return `${Math.round(rate * 100)}%`
}

function formatCoverage(row: EvolutionRow): string {
  const numerator = row.accepted + row.rejected_rework
  const denominator = numerator + row.unknown
  if (denominator === 0) return '—'
  return `${Math.round((numerator / denominator) * 100)}% (${formatNumber(numerator)}/${formatNumber(denominator)})`
}

function DeltaChip({ deltaPp }: { deltaPp: number | null }) {
  if (deltaPp === null) {
    return <span className="pill">insufficient data</span>
  }
  if (deltaPp === 0) {
    return <span className="pill">—</span>
  }
  const up = deltaPp > 0
  const label = `${up ? '+' : ''}${deltaPp} pp`
  return <span className={up ? 'pill pill--ok' : 'pill pill--error'}>{label}</span>
}

export function EvolutionPanel({ rows }: EvolutionPanelProps) {
  const modelRows = rows.filter((row) => row.provider !== 'unattributed')
  const unattributedTotal = rows
    .filter((row) => row.provider === 'unattributed')
    .reduce((sum, row) => sum + row.unattributed, 0)

  if (modelRows.length === 0) {
    return <p className="empty-state">No evaluated answers yet</p>
  }

  return (
    <div className="evolution-panel">
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th scope="col">Provider / model</th>
              <th scope="col">Workload</th>
              <th scope="col">First-pass rate</th>
              <th scope="col">Accepted / Rejected</th>
              <th scope="col">Coverage</th>
              <th scope="col">vs. previous window</th>
            </tr>
          </thead>
          <tbody>
            {modelRows.map((row) => (
              <tr key={`${row.provider}/${row.model}/${row.workload}`}>
                <td title={`${row.provider} / ${row.model}`} className="cell-model">
                  {row.provider} / {row.model}
                </td>
                <td>{row.workload}</td>
                <td className="cell-numeric">{formatPercent(row.first_pass_rate)}</td>
                <td className="cell-numeric">
                  {formatNumber(row.accepted)} / {formatNumber(row.rejected_rework)}
                </td>
                <td className="cell-numeric">{formatCoverage(row)}</td>
                <td>
                  <DeltaChip deltaPp={row.delta_pp} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {unattributedTotal > 0 ? (
        <p className="text-muted">
          {formatNumber(unattributedTotal)} delivered answer{unattributedTotal === 1 ? '' : 's'} this window could
          not be attributed to a specific model and are excluded from the rows above.
        </p>
      ) : null}
      <p className="text-muted">
        Feedback coverage is selective and these rates are not a universal quality score.
      </p>
    </div>
  )
}
