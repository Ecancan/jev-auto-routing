import { useState } from 'react'
import type { FormEvent } from 'react'
import { api, ApiError } from '../api/client'
import type { RouteCandidate, RouteValue, RouterConfig, RoutedProvider, SelectionPolicy } from '../api/types'

interface RoutesSettingsFormProps {
  config: RouterConfig | null
  onSaved: (config: RouterConfig) => void
  onDirtyChange: (dirty: boolean) => void
}

const PROVIDERS: RoutedProvider[] = ['openrouter', 'openai-codex', 'anthropic', 'opencode-console', 'opencode-go']
const MODEL_RE = /^[A-Za-z0-9][A-Za-z0-9._:/+-]{0,199}$/

const ROUTING_MODES = [
  { value: 'subscription_pool', label: 'Subscription pool — balance across all subscriptions' },
  { value: 'legacy', label: 'Legacy — single subscription / budget / premium route' },
] as const
type RoutingMode = (typeof ROUTING_MODES)[number]['value']

const POLICY_ROUTES = ['budget', 'premium'] as const

interface RouteEditState {
  isArray: boolean
  candidates: RouteCandidate[]
}

interface FormState {
  decisionModel: string
  premiumEnabled: boolean
  allowDelegation: boolean
  fallbackFreeOnly: boolean
  minConfidence: string
  minBalance: string
  routingMode: RoutingMode
  modelSelection: Record<string, SelectionPolicy>
  routes: Record<string, RouteEditState>
}

function toEditState(routes: Record<string, RouteValue>): Record<string, RouteEditState> {
  const result: Record<string, RouteEditState> = {}
  for (const [name, value] of Object.entries(routes)) {
    const isArray = Array.isArray(value)
    result[name] = { isArray, candidates: isArray ? [...value] : [value] }
  }
  return result
}

function fromConfig(config: RouterConfig): FormState {
  const mode = config.routing_mode === 'legacy' ? 'legacy' : 'subscription_pool'
  return {
    decisionModel: config.decision_model,
    premiumEnabled: config.premium_enabled,
    allowDelegation: config.allow_delegation ?? false,
    fallbackFreeOnly: config.fallback_free_only ?? false,
    minConfidence: String(config.min_confidence),
    minBalance: String(config.minimum_openrouter_balance_usd),
    routingMode: mode,
    modelSelection: { ...(config.model_selection ?? {}) },
    routes: toEditState(config.routes),
  }
}

type FieldErrors = Record<string, string>

function validate(form: FormState): FieldErrors {
  const errors: FieldErrors = {}
  if (!MODEL_RE.test(form.decisionModel)) {
    errors.decisionModel = 'Use letters, numbers, and . _ : / + - only.'
  }
  const confidence = Number(form.minConfidence)
  if (!Number.isFinite(confidence) || confidence < 0 || confidence > 1) {
    errors.minConfidence = 'Enter a number between 0 and 1.'
  }
  const balance = Number(form.minBalance)
  if (!Number.isFinite(balance) || balance < 0) {
    errors.minBalance = 'Enter a number of 0 or more.'
  }
  for (const routeName of POLICY_ROUTES) {
    const policy = form.modelSelection[routeName]
    if (!policy) continue
    for (const field of ['minimum_context', 'max_input_usd_per_million', 'max_output_usd_per_million'] as const) {
      const value = policy[field]
      if (value !== undefined && (!Number.isFinite(value) || value < 0)) {
        errors[`policy.${routeName}.${field}`] = 'Enter a number of 0 or more.'
      }
    }
  }
  for (const [name, route] of Object.entries(form.routes)) {
    if (route.isArray && route.candidates.length === 0) {
      errors[`route.${name}`] = 'At least one candidate is required.'
    }
    route.candidates.forEach((candidate, i) => {
      const key = `route.${name}.${i}`
      if (!MODEL_RE.test(candidate.model)) {
        errors[key] = 'Use letters, numbers, and . _ : / + - only.'
      } else if (candidate.provider === 'openrouter' && !candidate.model.includes('/')) {
        errors[key] = 'OpenRouter models need a vendor/model form.'
      }
    })
  }
  return errors
}

/** Settings editor for routing + policy. Validates inline before it ever reaches the server. */
export function RoutesSettingsForm({ config, onSaved, onDirtyChange }: RoutesSettingsFormProps) {
  const [form, setForm] = useState<FormState | null>(config ? fromConfig(config) : null)
  const [errors, setErrors] = useState<FieldErrors>({})
  const [saving, setSaving] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const [dirty, setDirty] = useState(false)
  // Resync the form from a changed `config` prop (the 30s poll) as long as
  // the operator isn't mid-edit. This is React's documented "adjust state
  // when a prop changes" pattern: a plain conditional `setState` call during
  // render, guarded by tracking the previous prop value, rather than an
  // effect -- an effect here would commit the stale form first and only
  // then re-render with the synced one, doing the work twice.
  const [prevConfig, setPrevConfig] = useState(config)
  if (config !== prevConfig) {
    setPrevConfig(config)
    if (config && !dirty) {
      setForm(fromConfig(config))
    }
  }

  const markDirty = () => {
    setDirty(true)
    onDirtyChange(true)
  }

  const update = (patch: Partial<FormState>) => {
    setForm((prev) => (prev ? { ...prev, ...patch } : prev))
    markDirty()
  }

  const updateCandidate = (routeName: string, index: number, patch: Partial<RouteCandidate>) => {
    setForm((prev) => {
      if (!prev) return prev
      const route = prev.routes[routeName]
      const candidates = route.candidates.map((c, i) => (i === index ? { ...c, ...patch } : c))
      return { ...prev, routes: { ...prev.routes, [routeName]: { ...route, candidates } } }
    })
    markDirty()
  }

  const updatePolicy = (routeName: string, patch: Partial<SelectionPolicy>) => {
    setForm((prev) => {
      if (!prev) return prev
      const current = prev.modelSelection[routeName] ?? {}
      return { ...prev, modelSelection: { ...prev.modelSelection, [routeName]: { ...current, ...patch } } }
    })
    markDirty()
  }

  const addCandidate = (routeName: string) => {
    setForm((prev) => {
      if (!prev) return prev
      const route = prev.routes[routeName]
      const candidates = [...route.candidates, { provider: 'openrouter' as RoutedProvider, model: '' }]
      return { ...prev, routes: { ...prev.routes, [routeName]: { ...route, candidates } } }
    })
    markDirty()
  }

  const removeCandidate = (routeName: string, index: number) => {
    setForm((prev) => {
      if (!prev) return prev
      const route = prev.routes[routeName]
      const candidates = route.candidates.filter((_, i) => i !== index)
      return { ...prev, routes: { ...prev.routes, [routeName]: { ...route, candidates } } }
    })
    markDirty()
  }

  const reload = () => {
    if (config) setForm(fromConfig(config))
    setDirty(false)
    onDirtyChange(false)
    setMessage('Reloaded saved configuration.')
  }

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!form) return
    const fieldErrors = validate(form)
    setErrors(fieldErrors)
    if (Object.keys(fieldErrors).length > 0) {
      setMessage('Fix the highlighted fields before saving.')
      return
    }
    setSaving(true)
    setMessage(null)
    try {
      const routes: Record<string, RouteValue> = {}
      for (const [name, route] of Object.entries(form.routes)) {
        routes[name] = route.isArray ? route.candidates : route.candidates[0]
      }
      const result = await api.updateConfig({
        routes,
        decision_model: form.decisionModel,
        premium_enabled: form.premiumEnabled,
        allow_delegation: form.allowDelegation,
        fallback_free_only: form.fallbackFreeOnly,
        routing_mode: form.routingMode,
        model_selection: form.modelSelection,
        min_confidence: Number(form.minConfidence),
        minimum_openrouter_balance_usd: Number(form.minBalance),
      })
      onSaved(result.config)
      setDirty(false)
      onDirtyChange(false)
      setMessage('Routes saved and the shared config and session cache were refreshed.')
    } catch (err) {
      setMessage(err instanceof ApiError ? err.message : 'Save failed')
    } finally {
      setSaving(false)
    }
  }

  if (!form) {
    return <p className="empty-state">Sign in to edit routes and policy.</p>
  }

  return (
    <form
      className="panel routes-form"
      onSubmit={handleSubmit}
      aria-label="Routes and policy settings"
      noValidate
    >
      <h3>Routes</h3>
      <div className="field">
        <label htmlFor="decision-model">Jev decision model</label>
        <input
          id="decision-model"
          value={form.decisionModel}
          onChange={(e) => update({ decisionModel: e.target.value })}
          aria-invalid={errors.decisionModel ? true : undefined}
          aria-describedby={errors.decisionModel ? 'decision-model-error' : undefined}
        />
        {errors.decisionModel ? (
          <p id="decision-model-error" role="alert" className="form-error">
            {errors.decisionModel}
          </p>
        ) : null}
      </div>

      <label className="field-checkbox">
        <input
          type="checkbox"
          checked={form.premiumEnabled}
          onChange={(e) => update({ premiumEnabled: e.target.checked })}
        />
        Allow premium spending
      </label>
      <label className="field-checkbox">
        <input
          type="checkbox"
          checked={form.allowDelegation}
          onChange={(e) => update({ allowDelegation: e.target.checked })}
        />
        Allow delegation
      </label>
      <label className="field-checkbox">
        <input
          type="checkbox"
          checked={form.fallbackFreeOnly}
          onChange={(e) => update({ fallbackFreeOnly: e.target.checked })}
        />
        Free-only fallback — when no subscription serves, use only live zero-price models (never paid budget)
      </label>

      <div className="field">
        <label htmlFor="routing-mode">Routing mode</label>
        <select
          id="routing-mode"
          value={form.routingMode}
          onChange={(e) => update({ routingMode: e.target.value as RoutingMode })}
        >
          {ROUTING_MODES.map((mode) => (
            <option key={mode.value} value={mode.value}>
              {mode.label}
            </option>
          ))}
        </select>
      </div>

      {POLICY_ROUTES.map((routeName) => {
        const policy = form.modelSelection[routeName] ?? {}
        return (
          <fieldset key={routeName} className="route-group">
            <legend>{routeName} selection policy</legend>
            <label className="field-checkbox">
              <input
                type="checkbox"
                checked={policy.allow_free ?? false}
                onChange={(e) => updatePolicy(routeName, { allow_free: e.target.checked })}
              />
              Allow free (:free) models
            </label>
            <label className="field-inline">
              <span>Minimum context</span>
              <input
                aria-label={`${routeName} minimum context`}
                type="number"
                min={0}
                value={String(policy.minimum_context ?? '')}
                onChange={(e) =>
                  updatePolicy(routeName, {
                    minimum_context: e.target.value === '' ? undefined : Number(e.target.value),
                  })
                }
              />
            </label>
            <label className="field-inline">
              <span>Max input USD / 1M</span>
              <input
                aria-label={`${routeName} max input price`}
                type="number"
                min={0}
                step={0.01}
                value={String(policy.max_input_usd_per_million ?? '')}
                onChange={(e) =>
                  updatePolicy(routeName, {
                    max_input_usd_per_million: e.target.value === '' ? undefined : Number(e.target.value),
                  })
                }
              />
            </label>
            <label className="field-inline">
              <span>Max output USD / 1M</span>
              <input
                aria-label={`${routeName} max output price`}
                type="number"
                min={0}
                step={0.01}
                value={String(policy.max_output_usd_per_million ?? '')}
                onChange={(e) =>
                  updatePolicy(routeName, {
                    max_output_usd_per_million: e.target.value === '' ? undefined : Number(e.target.value),
                  })
                }
              />
            </label>
            {(['minimum_context', 'max_input_usd_per_million', 'max_output_usd_per_million'] as const).map((field) => {
              const errorKey = `policy.${routeName}.${field}`
              return errors[errorKey] ? (
                <p key={errorKey} role="alert" className="form-error">
                  {errors[errorKey]}
                </p>
              ) : null
            })}
          </fieldset>
        )
      })}

      <div className="field">
        <label htmlFor="min-confidence">Minimum confidence (0–1)</label>
        <input
          id="min-confidence"
          type="number"
          min={0}
          max={1}
          step={0.01}
          value={form.minConfidence}
          onChange={(e) => update({ minConfidence: e.target.value })}
          aria-invalid={errors.minConfidence ? true : undefined}
          aria-describedby={errors.minConfidence ? 'min-confidence-error' : undefined}
        />
        {errors.minConfidence ? (
          <p id="min-confidence-error" role="alert" className="form-error">
            {errors.minConfidence}
          </p>
        ) : null}
      </div>

      <div className="field">
        <label htmlFor="min-balance">Minimum OpenRouter balance (USD)</label>
        <input
          id="min-balance"
          type="number"
          min={0}
          step={0.01}
          value={form.minBalance}
          onChange={(e) => update({ minBalance: e.target.value })}
          aria-invalid={errors.minBalance ? true : undefined}
          aria-describedby={errors.minBalance ? 'min-balance-error' : undefined}
        />
        {errors.minBalance ? (
          <p id="min-balance-error" role="alert" className="form-error">
            {errors.minBalance}
          </p>
        ) : null}
      </div>

      {Object.entries(form.routes).map(([name, route]) => (
        <fieldset key={name} className="route-group">
          <legend>{name}</legend>
          {errors[`route.${name}`] ? (
            <p role="alert" className="form-error">
              {errors[`route.${name}`]}
            </p>
          ) : null}
          {route.candidates.map((candidate, i) => {
            const errorKey = `route.${name}.${i}`
            return (
              <div className="route-candidate" key={i}>
                <label className="field-inline">
                  <span>Provider</span>
                  <select
                    aria-label={`${name} provider ${i + 1}`}
                    value={candidate.provider}
                    onChange={(e) => updateCandidate(name, i, { provider: e.target.value as RoutedProvider })}
                  >
                    {PROVIDERS.map((p) => (
                      <option key={p} value={p}>
                        {p}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="field-inline">
                  <span>Fallback model</span>
                  <input
                    aria-label={`${name} fallback model ${i + 1}`}
                    value={candidate.model}
                    onChange={(e) => updateCandidate(name, i, { model: e.target.value })}
                    aria-invalid={errors[errorKey] ? true : undefined}
                  />
                </label>
                {candidate.credential ? <span className="pill">cred: {candidate.credential}</span> : null}
                {route.isArray && route.candidates.length > 1 ? (
                  <button type="button" onClick={() => removeCandidate(name, i)} aria-label={`Remove ${name} candidate ${i + 1}`}>
                    Remove
                  </button>
                ) : null}
                {errors[errorKey] ? (
                  <p role="alert" className="form-error">
                    {errors[errorKey]}
                  </p>
                ) : null}
              </div>
            )
          })}
          {route.isArray ? (
            <button type="button" onClick={() => addCandidate(name)}>
              Add fallback candidate
            </button>
          ) : null}
        </fieldset>
      ))}

      <p className="text-muted">
        The model field is a fallback; Jev can still choose a different eligible live-catalog model. A route name
        is not a payment type.
      </p>

      <div className="button-row">
        <button type="submit" disabled={saving}>
          {saving ? 'Saving…' : 'Save'}
        </button>
        <button type="button" onClick={reload} disabled={saving}>
          Reload saved
        </button>
      </div>
      {message ? <p role="status">{message}</p> : null}
    </form>
  )
}
