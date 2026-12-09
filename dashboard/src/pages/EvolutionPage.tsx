import { useCallback } from 'react'
import { api } from '@/api/client'
import type { EvolutionResponse, EvolutionRow } from '@/api/types'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { Empty } from '@/components/app/Empty'
import { PageHeader } from '@/components/app/PageHeader'
import { Panel } from '@/components/app/Panel'
import { RoutePath } from '@/components/app/RoutePath'
import { formatNumber } from '@/lib/format'
import { cn } from '@/lib/utils'
import { useSession } from '@/state/session-context'
import { usePolling } from '@/state/usePolling'

export function EvolutionPage() {
  const session = useSession()
  const fetchEvolution = useCallback(() => api.evolution(), [])
  const evolution = usePolling<EvolutionResponse>(fetchEvolution, 60_000, false, session.expire)
  const rows = (evolution.data?.rows ?? []).filter((row) => row.provider !== 'unattributed')
  const unattributed = (evolution.data?.rows ?? []).filter((row) => row.provider === 'unattributed').reduce((sum, row) => sum + row.unattributed, 0)

  return (
    <>
      <PageHeader
        title="Model evolution"
        description="First-pass acceptance per model and workload, last 7 complete days against the 7 before. Feedback is selective, so this is not a universal quality score"
      />
      <Panel bodyClassName="p-0">
        {evolution.loading ? (
          <Empty>Loading</Empty>
        ) : rows.length === 0 ? (
          <Empty>{evolution.error ?? 'No evaluated answers yet'}</Empty>
        ) : (
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead className="pl-5">Model</TableHead>
                <TableHead>Workload</TableHead>
                <TableHead className="text-right">First pass</TableHead>
                <TableHead className="text-right">Accepted / rework</TableHead>
                <TableHead className="text-right">Coverage</TableHead>
                <TableHead className="pr-5 text-right">vs previous week</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((row) => (
                <TableRow key={`${row.provider}/${row.model}/${row.workload}`}>
                  <TableCell className="pl-5">
                    <RoutePath provider={row.provider} model={row.model} />
                  </TableCell>
                  <TableCell className="text-subtle">{row.workload}</TableCell>
                  <TableCell className="text-right font-mono tabular">{row.first_pass_rate === null ? '—' : `${Math.round(row.first_pass_rate * 100)}%`}</TableCell>
                  <TableCell className="text-right font-mono tabular">
                    {formatNumber(row.accepted)} / {formatNumber(row.rejected_rework)}
                  </TableCell>
                  <TableCell className="text-right font-mono text-subtle tabular">{coverage(row)}</TableCell>
                  <TableCell className="pr-5 text-right">
                    <Delta value={row.delta_pp} />
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </Panel>
      {unattributed > 0 ? (
        <p className="mt-4 text-[12px] text-muted-foreground">
          {formatNumber(unattributed)} delivered answers could not be tied to a model and are left out
        </p>
      ) : null}
    </>
  )
}

function coverage(row: EvolutionRow): string {
  const judged = row.accepted + row.rejected_rework
  const total = judged + row.unknown
  return total === 0 ? '—' : `${Math.round((judged / total) * 100)}%`
}

function Delta({ value }: { value: number | null }) {
  if (value === null) return <span className="text-[13px] text-muted-foreground">Too few answers</span>
  if (value === 0) return <span className="font-mono text-muted-foreground">0 pp</span>
  return (
    <span className={cn('font-mono tabular', value > 0 ? 'text-positive' : 'text-destructive')}>
      {value > 0 ? '+' : ''}
      {value} pp
    </span>
  )
}
