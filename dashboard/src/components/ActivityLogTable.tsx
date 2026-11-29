import { useMemo, useState } from 'react'
import type { RecentEvent } from '../api/types'
import { formatNumber, formatTimestamp, formatUsd } from '../lib/format'

interface ActivityLogTableProps {
  events: RecentEvent[]
}

type SortKey = 'ts' | 'cost_usd' | 'calls'
type KindFilter = 'all' | 'inference' | 'decision'

const SORTERS: Record<SortKey, (a: RecentEvent, b: RecentEvent) => number> = {
  ts: (a, b) => b.ts - a.ts,
  cost_usd: (a, b) => (b.cost_usd ?? -1) - (a.cost_usd ?? -1),
  calls: () => 0,
}

export function ActivityLogTable({ events }: ActivityLogTableProps) {
  const [kindFilter, setKindFilter] = useState<KindFilter>('all')
  const [providerFilter, setProviderFilter] = useState('all')
  const [sortKey, setSortKey] = useState<SortKey>('ts')

  const providers = useMemo(
    () => Array.from(new Set(events.map((e) => e.provider))).sort(),
    [events],
  )

  const rows = useMemo(() => {
    let filtered = events
    if (kindFilter !== 'all') filtered = filtered.filter((e) => e.kind === kindFilter)
    if (providerFilter !== 'all') filtered = filtered.filter((e) => e.provider === providerFilter)
    return filtered.slice().sort(SORTERS[sortKey])
  }, [events, kindFilter, providerFilter, sortKey])

  return (
    <div className="activity-log">
      <div className="activity-log__filters" role="group" aria-label="Filter activity log">
        <label className="field-inline">
          <span>Kind</span>
          <select value={kindFilter} onChange={(e) => setKindFilter(e.target.value as KindFilter)}>
            <option value="all">All</option>
            <option value="inference">Inference</option>
            <option value="decision">Decision</option>
          </select>
        </label>
        <label className="field-inline">
          <span>Provider</span>
          <select value={providerFilter} onChange={(e) => setProviderFilter(e.target.value)}>
            <option value="all">All</option>
            {providers.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
        </label>
        <label className="field-inline">
          <span>Sort by</span>
          <select value={sortKey} onChange={(e) => setSortKey(e.target.value as SortKey)}>
            <option value="ts">Most recent</option>
            <option value="cost_usd">Highest cost</option>
          </select>
        </label>
      </div>
      {rows.length === 0 ? (
        <p className="empty-state">No calls recorded yet. They will appear here once Auto handles its first request.</p>
      ) : (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th scope="col">Time</th>
                <th scope="col">Kind</th>
                <th scope="col">Provider / model</th>
                <th scope="col">Route</th>
                <th scope="col">Reason</th>
                <th scope="col">Tokens</th>
                <th scope="col">Cost</th>
                <th scope="col">Status</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((event, i) => (
                <tr key={`${event.ts}-${i}`}>
                  <td>{formatTimestamp(event.ts)}</td>
                  <td>
                    <span className={event.kind === 'decision' ? 'pill pill--decision' : 'pill'}>{event.kind}</span>
                  </td>
                  <td title={`${event.provider} / ${event.model}`} className="cell-model">
                    {event.provider} / {event.model}
                  </td>
                  <td>
                    {event.route || '—'} <span className="text-muted">· {event.access_mode}</span>
                  </td>
                  <td className="text-secondary">{event.reason || event.model_reason || '—'}</td>
                  <td className="cell-numeric">
                    {formatNumber(event.input_tokens)} / {formatNumber(event.output_tokens)}
                  </td>
                  <td className="cell-numeric">{event.cost_usd === null ? '—' : formatUsd(event.cost_usd)}</td>
                  <td>
                    <span className={event.status === 'complete' ? 'pill' : 'pill pill--error'}>{event.status}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
