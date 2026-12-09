import { useCallback, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { RefreshCw } from 'lucide-react'
import { toast } from 'sonner'
import { api, ApiError } from '@/api/client'
import type { SystemInfo } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Empty } from '@/components/app/Empty'
import { PageHeader } from '@/components/app/PageHeader'
import { Panel } from '@/components/app/Panel'
import { StatusDot } from '@/components/app/StatusDot'
import { formatDuration, formatRelative } from '@/lib/format'
import { useSession } from '@/state/session-context'
import { usePolling } from '@/state/usePolling'

export function SystemPage() {
  const session = useSession()
  const fetchSystem = useCallback(() => api.system(), [])
  const system = usePolling<SystemInfo>(fetchSystem, 15_000, false, session.expire)
  const info = system.data

  return (
    <>
      <PageHeader title="System" description="This router instance, its capability matrix and how clients authenticate" />
      {!info ? (
        <Panel>
          <Empty>{system.error ?? 'Loading'}</Empty>
        </Panel>
      ) : (
        <div className="grid gap-3 xl:grid-cols-2">
          <MachinePanel info={info} onSaved={system.refresh} />
          <MatrixPanel info={info} onChanged={system.refresh} />
          <Panel title="Instance" className="xl:col-span-2" bodyClassName="p-0">
            <dl className="grid divide-y">
              <Row label="Host name" value={<span className="font-mono">{info.hostname}</span>} />
              <Row label="Revision" value={<span className="font-mono">{info.revision ?? 'Not a git checkout'}</span>} />
              <Row label="Configuration file" value={<span className="font-mono">{info.config_path}</span>} />
              <Row
                label="API token"
                value={
                  <span>
                    <span className="font-mono">sha256 {info.token_fingerprint ?? '—'}</span>
                    <span className="text-muted-foreground"> · harnesses send it as a bearer token; it is not a panel password</span>
                  </span>
                }
              />
              <Row label="Panel sessions" value={`${info.session_hours} h, then sign in again`} />
            </dl>
          </Panel>
        </div>
      )}
    </>
  )
}

function Row({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="grid gap-1 px-5 py-3 sm:grid-cols-[200px_1fr] sm:gap-6">
      <dt className="text-[13px] text-muted-foreground">{label}</dt>
      <dd className="min-w-0 truncate text-[13px]">{value}</dd>
    </div>
  )
}

function MachinePanel({ info, onSaved }: { info: SystemInfo; onSaved: () => Promise<void> }) {
  const [label, setLabel] = useState(info.machine)
  const [busy, setBusy] = useState(false)
  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setBusy(true)
    try {
      await api.setMachineLabel(label.trim())
      toast.success('Machine label saved')
      await onSaved()
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : 'Save failed')
    } finally {
      setBusy(false)
    }
  }
  return (
    <Panel title="Machine label" description="Shown on the overview so you can tell routers apart">
      <form onSubmit={submit} className="flex gap-2">
        <Input aria-label="Machine label" value={label} placeholder={info.hostname} onChange={(e) => setLabel(e.target.value)} />
        <Button type="submit" variant="secondary" disabled={busy || !label.trim() || label.trim() === info.machine}>
          Save
        </Button>
      </form>
    </Panel>
  )
}

function MatrixPanel({ info, onChanged }: { info: SystemInfo; onChanged: () => Promise<void> }) {
  const [busy, setBusy] = useState(false)
  const m = info.matrix
  const rebuild = async () => {
    setBusy(true)
    try {
      const result = await api.refreshMatrix()
      toast.success(result.started ? 'Rebuild started in the background' : 'A rebuild is already running')
      await onChanged()
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : 'Could not start the rebuild')
    } finally {
      setBusy(false)
    }
  }
  return (
    <Panel
      title="Capability matrix"
      description="Live model catalog, prices and benchmark scores the router picks from"
      actions={
        <Button variant="secondary" size="sm" onClick={() => void rebuild()} disabled={busy || m.matrix_refresh_running}>
          <RefreshCw className={m.matrix_refresh_running ? 'animate-spin' : undefined} /> Rebuild now
        </Button>
      }
    >
      <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
        <StatusDot
          tone={m.matrix_refresh_running ? 'warn' : m.matrix_stale ? 'warn' : 'live'}
          label={m.matrix_refresh_running ? 'Rebuilding' : m.matrix_stale ? 'Stale' : 'Fresh'}
        />
        <span className="text-[13px] text-muted-foreground">
          {m.matrix_last_build_at ? `Built ${formatRelative(m.matrix_last_build_at)} · ${formatDuration(m.matrix_age_seconds)} old` : 'Never built on this host'}
        </span>
      </div>
    </Panel>
  )
}
