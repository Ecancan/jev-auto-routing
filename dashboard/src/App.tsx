import { useCallback, useState } from 'react'
import './App.css'
import { ActivityLogTable } from './components/ActivityLogTable'
import { EvolutionPanel } from './components/EvolutionPanel'
import { IdentityBar } from './components/IdentityBar'
import { IntegrationsPanel } from './components/IntegrationsPanel'
import { LoginForm } from './components/LoginForm'
import { MetricCard } from './components/MetricCard'
import { ModelBreakdownTable } from './components/ModelBreakdownTable'
import { RoutesSettingsForm } from './components/RoutesSettingsForm'
import { AllowedHostsPanel } from './components/AllowedHostsPanel'
import { SpendChart } from './components/SpendChart'
import { StatusDot } from './components/StatusDot'
import { Tabs } from './components/Tabs'
import type { TabDef } from './components/Tabs'
import { api } from './api/client'
import type { EvolutionResponse, IntegrationsStatus, RouterConfig, StatsResponse } from './api/types'
import { usePolling } from './state/usePolling'
import { useSession } from './state/useSession'
import { formatClock, formatNumber, formatUsd } from './lib/format'

const STATS_INTERVAL_MS = 30_000
const TAB_IDS = ['overview', 'activity', 'evolution', 'integrations', 'settings'] as const
type TabId = (typeof TAB_IDS)[number]

export default function App() {
  const session = useSession()
  const [settingsDirty, setSettingsDirty] = useState(false)
  const [lastRefreshed, setLastRefreshed] = useState<Date | null>(null)
  const [activeTab, setActiveTab] = useState<TabId>('overview')

  const fetchStats = useCallback(async () => {
    const data = await api.stats()
    setLastRefreshed(new Date())
    return data
  }, [])
  const stats = usePolling<StatsResponse>(fetchStats, STATS_INTERVAL_MS, false)

  const authenticated = session.status === 'signed_in'

  // No `authenticated` gate here: that created a stale-closure race where a
  // refresh forced immediately after sign-in could still read the
  // pre-sign-in closure and skip the request. The server already gates
  // these endpoints (401 -> onUnauthorized below), so this hook only needs
  // to ask and let that handle the unauthenticated case.
  const fetchConfig = useCallback(async () => api.config(), [])
  const config = usePolling<RouterConfig | null>(fetchConfig, STATS_INTERVAL_MS, settingsDirty, session.markSignedOut)

  const fetchIntegrations = useCallback(async () => api.integrationsStatus(), [])
  const integrations = usePolling<IntegrationsStatus | null>(
    fetchIntegrations,
    STATS_INTERVAL_MS,
    false,
    session.markSignedOut,
  )

  const fetchEvolution = useCallback(async () => api.evolution(), [])
  const evolution = usePolling<EvolutionResponse | null>(
    fetchEvolution,
    STATS_INTERVAL_MS,
    false,
    session.markSignedOut,
  )

  const handleSignIn = async (token: string) => {
    await session.signIn(token)
    await Promise.all([config.refresh(), integrations.refresh(), evolution.refresh()])
  }

  const handleSignOut = async () => {
    await session.signOut()
  }

  const totals = stats.data?.totals
  const live = !stats.error && stats.data !== null

  const overviewTab = (
    <>
      {stats.loading ? (
        <p className="empty-state" role="status">
          Loading statistics…
        </p>
      ) : stats.error ? (
        <p role="alert" className="form-error">
          {stats.error}
        </p>
      ) : (
        <>
          <section className="metrics-grid" aria-label="Totals">
            <MetricCard label="Model calls" value={formatNumber(totals?.calls)} sub="All time" />
            <MetricCard
              label="Reported spend"
              value={formatUsd(totals?.known_cost)}
              sub="USD · sum of known costs, a lower bound"
              accent
            />
            <MetricCard label="Jev decisions" value={formatNumber(totals?.decisions)} sub="Routing + model selection" />
            <MetricCard
              label="Tokens processed"
              value={formatNumber((totals?.input_tokens ?? 0) + (totals?.output_tokens ?? 0))}
              sub={`${formatNumber(totals?.input_tokens)} in / ${formatNumber(totals?.output_tokens)} out`}
            />
          </section>

          <section className="section-split">
            <div className="panel">
              <div className="section-head">
                <h2>Spend over time</h2>
                <span className="text-muted">Last 30 days · reported USD</span>
              </div>
              <SpendChart daily={stats.data?.daily ?? []} />
            </div>
            <div className="panel">
              <div className="section-head">
                <h2>Routed models</h2>
                <span className="text-muted">By call count</span>
              </div>
              <ModelBreakdownTable models={stats.data?.models ?? []} />
            </div>
          </section>
        </>
      )}
    </>
  )

  const activityTab = stats.loading ? (
    <p className="empty-state" role="status">
      Loading statistics…
    </p>
  ) : stats.error ? (
    <p role="alert" className="form-error">
      {stats.error}
    </p>
  ) : (
    <section className="panel">
      <div className="section-head">
        <h2>Activity log</h2>
        <span className="text-muted">Last 100 events · content is never stored</span>
      </div>
      <ActivityLogTable events={stats.data?.recent ?? []} />
    </section>
  )

  const integrationsTab = authenticated ? (
    <IntegrationsPanel integrations={integrations.data} onChanged={async () => { await integrations.refresh() }} />
  ) : (
    <p className="empty-state">Sign in to see integration status.</p>
  )

  const evolutionTab = !authenticated ? (
    <p className="empty-state">Sign in to see the model evolution report.</p>
  ) : evolution.loading ? (
    <p className="empty-state" role="status">
      Loading evolution metrics…
    </p>
  ) : evolution.error ? (
    <p role="alert" className="form-error">
      {evolution.error}
    </p>
  ) : (
    <EvolutionPanel rows={evolution.data?.rows ?? []} />
  )

  const settingsTab = authenticated ? (
    <>
      <RoutesSettingsForm
        config={config.data}
        onSaved={() => {
          void config.refresh()
        }}
        onDirtyChange={setSettingsDirty}
      />
      <AllowedHostsPanel
        config={config.data}
        onSaved={() => {
          void config.refresh()
        }}
      />
    </>
  ) : (
    <p className="empty-state">Sign in to edit routes and policy.</p>
  )

  const tabs: TabDef[] = [
    { id: 'overview', label: 'Overview', content: overviewTab },
    { id: 'activity', label: 'Activity', content: activityTab },
    { id: 'evolution', label: 'Model Evolution', content: evolutionTab },
    { id: 'integrations', label: 'Integrations', content: integrationsTab },
    { id: 'settings', label: 'Settings', content: settingsTab },
  ]

  return (
    <div className="app-shell">
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>
      <header className="app-header">
        <div>
          <div className="eyebrow">Local provider / telemetry</div>
          <h1>
            Routewise<span className="accent-dot">.</span> Routing ledger
          </h1>
          <p className="text-secondary">
            The model <code>auto</code> stays visible in Hermes and OpenCode. This page shows what was actually
            routed underneath it, and what it reportedly cost.
          </p>
        </div>
        <div className="app-header__actions">
          <StatusDot live={live} label={live ? `Live · ${lastRefreshed ? formatClock(lastRefreshed) : ''}` : 'Disconnected'} />
          <button type="button" onClick={() => void stats.refresh()}>
            Refresh
          </button>
          {authenticated ? (
            <button type="button" onClick={() => void handleSignOut()}>
              Sign out
            </button>
          ) : null}
        </div>
      </header>

      <main id="main-content">
        <IdentityBar identity={stats.data?.identity ?? null} latestSuccess={stats.data?.latest_success ?? null} live={live} />

        {!authenticated ? <LoginForm pending={session.pending} error={session.error} onSubmit={handleSignIn} /> : null}

        <p className="privacy-note">
          Auto sends up to the first 4,000 characters of a new user message to Jev/OpenRouter for routing decisions.
          Do not use Auto for confidential prompts.
        </p>

        <Tabs tabs={tabs} active={activeTab} onChange={(id) => setActiveTab(id as TabId)} />
      </main>

      <footer className="app-footer">
        Local service on 127.0.0.1 · only session, model, token and cost metadata is stored · refreshes every 30
        seconds
      </footer>
    </div>
  )
}
