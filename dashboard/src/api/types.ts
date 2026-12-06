// Types mirror the real server responses exactly (ledger.py / management.py /
// proxy.py). Never invent fields: every optional/nullable value here reflects
// a case the Python side actually produces.

export interface Totals {
  events: number
  calls: number
  decisions: number
  known_cost: number
  unknown_cost: number
  input_tokens: number
  output_tokens: number
}

export interface ModelBreakdownRow {
  provider: string
  model: string
  kind: 'inference' | 'decision'
  calls: number
  known_cost: number
  unknown_cost: number
}

export interface DailyRow {
  day: string // YYYY-MM-DD, localtime
  events: number
  known_cost: number
}

export type AccessMode = 'subscription' | 'api' | 'unknown'

export interface RecentEvent {
  ts: number
  session: string
  kind: 'inference' | 'decision'
  provider: string
  model: string
  workload: string
  status: string
  reason: string
  model_reason: string
  route: string
  input_tokens: number | null
  output_tokens: number | null
  cost_usd: number | null
  // The three literals ledger.record() is ever called with (proxy.py); kept
  // narrow instead of `string` so a new basis value is caught at compile time.
  cost_basis: 'reported' | 'unreported' | 'subscription'
  access_mode: AccessMode
}

export interface LatestSuccess {
  ts: number
  provider: string
  model: string
}

export interface Identity {
  machine: string
  hostname: string
  routing_mode: string
}

export interface StatsResponse {
  latest_success: LatestSuccess | null
  totals: Totals
  models: ModelBreakdownRow[]
  daily: DailyRow[]
  recent: RecentEvent[]
  identity: Identity
}

export type RoutedProvider =
  | 'openrouter'
  | 'openai-codex'
  | 'anthropic'
  | 'opencode-console'
  | 'opencode-go'

export interface RouteCandidate {
  provider: RoutedProvider
  model: string
  credential?: string
}

// A route is either a single candidate or an ordered list of fallback
// candidates (subscription_pool policy ships lists; legacy routes ship a
// single object). Both shapes are valid per management.validate().
export type RouteValue = RouteCandidate | RouteCandidate[]

export interface SelectionPolicy {
  allow_free?: boolean
  minimum_context?: number
  max_input_usd_per_million?: number
  max_output_usd_per_million?: number
}

export interface DecisionBackend {
  provider: RoutedProvider
  model: string
}

export interface RouterConfig {
  decision_model: string
  decision_backends?: DecisionBackend[]
  min_confidence: number
  allow_delegation?: boolean
  premium_enabled: boolean
  fallback_free_only?: boolean
  minimum_openrouter_balance_usd: number
  model_selection?: Record<string, SelectionPolicy>
  routes: Record<string, RouteValue>
  routing_mode?: string
  allowed_hosts?: string[]
  // The pool policy block is machine-generated and read back verbatim; the
  // editor never writes to it, so its shape is left open here.
  pool?: Record<string, unknown>
}

export type ConfigPatch = Partial<
  Pick<
    RouterConfig,
    | 'routes'
    | 'model_selection'
    | 'decision_model'
    | 'premium_enabled'
    | 'fallback_free_only'
    | 'minimum_openrouter_balance_usd'
    | 'min_confidence'
    | 'allow_delegation'
    | 'decision_backends'
    | 'allowed_hosts'
    | 'routing_mode'
  >
>

export interface ConfigUpdateResponse {
  status: 'updated'
  config: RouterConfig
}

export interface IntegrationState {
  configured?: boolean
  verified: boolean
  verified_at?: number | null
  state: string
  access_mode?: 'api' | 'subscription' | 'system'
  routed?: boolean
  note: string
}

export interface IntegrationsStatus {
  openrouter: IntegrationState
  'openai-codex': IntegrationState
  'claude-subscription': IntegrationState
  'hermes-gateway': IntegrationState
  opencode: IntegrationState
}

// Mirrors management.evolution_report() / evolution/metrics.py exactly. A
// window's own stats (accepted/rejected/etc.) share this shape whether they
// are the current window or nested under `prior_window`; only the outer
// row carries provider/model/workload/delta_pp/min_sample.
export interface EvolutionWindowStats {
  accepted: number
  rejected_rework: number
  positive_reasoning: number
  unknown: number
  unattributed: number
  coverage: number | null
  first_pass_rate: number | null
  window_start: number
  window_end: number
}

export interface EvolutionRow extends EvolutionWindowStats {
  provider: string
  model: string
  workload: string
  prior_window: EvolutionWindowStats
  delta_pp: number | null
  min_sample: number
}

export interface EvolutionResponse {
  rows: EvolutionRow[]
}

export interface ApiErrorBody {
  error: { message: string }
}

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}
