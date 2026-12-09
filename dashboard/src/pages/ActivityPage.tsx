import { useMemo, useState } from 'react'
import { Search } from 'lucide-react'
import type { RecentEvent, StatsResponse } from '@/api/types'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { Empty } from '@/components/app/Empty'
import { PageHeader } from '@/components/app/PageHeader'
import { Panel } from '@/components/app/Panel'
import { RoutePath } from '@/components/app/RoutePath'
import { StatusDot } from '@/components/app/StatusDot'
import { formatNumber, formatTimestamp, formatUsd, plural } from '@/lib/format'
import type { PollResult } from '@/state/usePolling'

type KindFilter = 'all' | 'inference' | 'decision'
type StatusFilter = 'all' | 'complete' | 'error'

export function ActivityPage({ stats }: { stats: PollResult<StatsResponse> }) {
  const events = useMemo(() => stats.data?.recent ?? [], [stats.data?.recent])
  const [kind, setKind] = useState<KindFilter>('all')
  const [provider, setProvider] = useState('all')
  const [status, setStatus] = useState<StatusFilter>('all')
  const [query, setQuery] = useState('')
  const providers = useMemo(() => Array.from(new Set(events.map((e) => e.provider))).sort(), [events])

  const rows = useMemo(() => {
    const q = query.trim().toLowerCase()
    return events
      .filter((e) => kind === 'all' || e.kind === kind)
      .filter((e) => provider === 'all' || e.provider === provider)
      .filter((e) => status === 'all' || (status === 'complete' ? e.status === 'complete' : e.status !== 'complete'))
      .filter((e) => !q || [e.model, e.reason, e.model_reason, e.route, e.workload, e.session].some((v) => v?.toLowerCase().includes(q)))
      .sort((a, b) => b.ts - a.ts)
  }, [events, kind, provider, status, query])

  return (
    <>
      <PageHeader title="Activity" description="The last 100 routing decisions and model calls. Message content is never stored" />
      <Panel bodyClassName="p-0">
        <div className="flex flex-wrap items-center gap-2 border-b px-5 py-3">
          <div className="relative w-full max-w-64">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" strokeWidth={1.5} />
            <Input aria-label="Search" placeholder="Search" className="h-8 pl-8" value={query} onChange={(e) => setQuery(e.target.value)} />
          </div>
          <FilterSelect label="Kind" value={kind} onChange={(v) => setKind(v as KindFilter)} options={[['all', 'All kinds'], ['inference', 'Inference'], ['decision', 'Decision']]} />
          <FilterSelect label="Provider" value={provider} onChange={setProvider} options={[['all', 'All providers'], ...providers.map((p) => [p, p] as [string, string])]} />
          <FilterSelect label="Status" value={status} onChange={(v) => setStatus(v as StatusFilter)} options={[['all', 'Any status'], ['complete', 'Complete'], ['error', 'Failed']]} />
          <span className="ml-auto font-mono text-[12px] text-muted-foreground">{plural(rows.length, 'event')}</span>
        </div>
        {stats.loading ? (
          <Empty>Loading</Empty>
        ) : rows.length === 0 ? (
          <Empty>{events.length === 0 ? 'No calls recorded yet. They appear here after the first auto request' : 'Nothing matches these filters'}</Empty>
        ) : (
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead className="w-32 pl-5">Time</TableHead>
                <TableHead className="w-24">Kind</TableHead>
                <TableHead>Route</TableHead>
                <TableHead className="w-40">Lane</TableHead>
                <TableHead>Reason</TableHead>
                <TableHead className="w-32 text-right">Tokens in / out</TableHead>
                <TableHead className="w-28 text-right">Cost</TableHead>
                <TableHead className="w-28 pr-5">Status</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((event, i) => (
                <EventRow key={`${event.ts}-${i}`} event={event} />
              ))}
            </TableBody>
          </Table>
        )}
      </Panel>
    </>
  )
}

function EventRow({ event }: { event: RecentEvent }) {
  const reason = event.reason || event.model_reason || ''
  return (
    <TableRow>
      <TableCell className="pl-5 font-mono text-[12px] text-muted-foreground tabular">{formatTimestamp(event.ts)}</TableCell>
      <TableCell className="text-[13px] text-subtle">{event.kind === 'decision' ? 'Decision' : 'Inference'}</TableCell>
      <TableCell className="max-w-[320px]">
        <RoutePath provider={event.provider} model={event.model} />
      </TableCell>
      <TableCell className="text-[13px] text-subtle">
        {event.route || '—'}
        {event.access_mode && event.access_mode !== event.route ? <span className="text-muted-foreground"> · {event.access_mode}</span> : null}
      </TableCell>
      <TableCell className="max-w-[280px]">
        {reason ? (
          <Tooltip>
            <TooltipTrigger asChild>
              <span className="block truncate text-[13px] text-subtle">{reason}</span>
            </TooltipTrigger>
            <TooltipContent className="max-w-sm">
              {event.reason ? <p>Route: {event.reason}</p> : null}
              {event.model_reason ? <p>Model: {event.model_reason}</p> : null}
            </TooltipContent>
          </Tooltip>
        ) : (
          <span className="text-muted-foreground">—</span>
        )}
      </TableCell>
      <TableCell className="text-right font-mono text-[12px] tabular">
        {event.input_tokens === null ? '—' : `${formatNumber(event.input_tokens)} / ${formatNumber(event.output_tokens)}`}
      </TableCell>
      <TableCell className="text-right font-mono text-[12px] tabular">
        {event.cost_usd === null ? <span className="text-muted-foreground">{event.cost_basis === 'subscription' ? 'plan' : '—'}</span> : formatUsd(event.cost_usd)}
      </TableCell>
      <TableCell className="pr-5">
        <StatusDot tone={event.status === 'complete' ? 'live' : 'warn'} label={event.status === 'complete' ? 'Complete' : event.status} />
      </TableCell>
    </TableRow>
  )
}

function FilterSelect({ label, value, onChange, options }: { label: string; value: string; onChange: (v: string) => void; options: [string, string][] }) {
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger size="sm" aria-label={label} className="min-w-32">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {options.map(([v, text]) => (
          <SelectItem key={v} value={v}>
            {text}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}
