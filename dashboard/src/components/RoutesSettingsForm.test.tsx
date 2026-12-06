import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { RoutesSettingsForm } from './RoutesSettingsForm'
import type { RouterConfig } from '../api/types'
import { api } from '../api/client'

vi.mock('../api/client', () => ({
  api: { updateConfig: vi.fn() },
  ApiError: class ApiError extends Error {
    status: number
    constructor(status: number, message: string) {
      super(message)
      this.status = status
    }
  },
}))

function baseConfig(): RouterConfig {
  return {
    decision_model: 'typesafe/jev-1.13',
    min_confidence: 0.65,
    allow_delegation: true,
    premium_enabled: false,
    minimum_openrouter_balance_usd: 0.05,
    routes: {
      subscription: [{ provider: 'openai-codex', model: 'gpt-6.2-sol', credential: 'openai-codex' }],
      budget: { provider: 'openrouter', model: 'deepseek/deepseek-v3.2' },
      premium: { provider: 'openrouter', model: 'anthropic/claude-opus-4.6' },
    },
  }
}

describe('RoutesSettingsForm', () => {
  beforeEach(() => {
    vi.mocked(api.updateConfig).mockReset()
  })

  it('shows a prompt to sign in when there is no config', () => {
    render(<RoutesSettingsForm config={null} onSaved={vi.fn()} onDirtyChange={vi.fn()} />)
    expect(screen.getByText(/sign in to edit routes/i)).toBeInTheDocument()
  })

  it('rejects an OpenRouter model missing the vendor/model form', async () => {
    render(<RoutesSettingsForm config={baseConfig()} onSaved={vi.fn()} onDirtyChange={vi.fn()} />)
    const budgetModelField = screen.getByLabelText('budget fallback model 1')
    await userEvent.clear(budgetModelField)
    await userEvent.type(budgetModelField, 'deepseek-v3.2')
    await userEvent.click(screen.getByRole('button', { name: /^save$/i }))
    expect(screen.getByText(/vendor\/model form/i)).toBeInTheDocument()
    expect(api.updateConfig).not.toHaveBeenCalled()
  })

  it('rejects an out-of-range minimum confidence', async () => {
    render(<RoutesSettingsForm config={baseConfig()} onSaved={vi.fn()} onDirtyChange={vi.fn()} />)
    const confidence = screen.getByLabelText(/minimum confidence/i)
    await userEvent.clear(confidence)
    await userEvent.type(confidence, '1.5')
    await userEvent.click(screen.getByRole('button', { name: /^save$/i }))
    expect(screen.getByText(/number between 0 and 1/i)).toBeInTheDocument()
    expect(api.updateConfig).not.toHaveBeenCalled()
  })

  it('submits a valid patch and reports the dirty state', async () => {
    const onDirtyChange = vi.fn()
    const onSaved = vi.fn()
    const saved = baseConfig()
    vi.mocked(api.updateConfig).mockResolvedValue({ status: 'updated', config: saved })
    render(<RoutesSettingsForm config={baseConfig()} onSaved={onSaved} onDirtyChange={onDirtyChange} />)

    const decisionModel = screen.getByLabelText(/jev decision model/i)
    await userEvent.type(decisionModel, '-next')
    expect(onDirtyChange).toHaveBeenCalledWith(true)

    await userEvent.click(screen.getByRole('button', { name: /^save$/i }))
    await waitFor(() => expect(api.updateConfig).toHaveBeenCalled())
    expect(onSaved).toHaveBeenCalledWith(saved)
    expect(onDirtyChange).toHaveBeenLastCalledWith(false)
  })

  it('adds and removes fallback candidates on an array-valued route', async () => {
    render(<RoutesSettingsForm config={baseConfig()} onSaved={vi.fn()} onDirtyChange={vi.fn()} />)
    await userEvent.click(screen.getByRole('button', { name: /add fallback candidate/i }))
    expect(screen.getByLabelText('subscription fallback model 2')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /remove subscription candidate 2/i }))
    expect(screen.queryByLabelText('subscription fallback model 2')).not.toBeInTheDocument()
  })

  it('saves routing mode, free-only fallback and per-route free policy', async () => {
    const cfg = baseConfig()
    cfg.routing_mode = 'subscription_pool'
    cfg.model_selection = { budget: { allow_free: false, minimum_context: 100000 } }
    const saved = { ...cfg, routing_mode: 'legacy', fallback_free_only: true }
    vi.mocked(api.updateConfig).mockResolvedValue({ status: 'updated', config: saved })
    const onSaved = vi.fn()
    render(<RoutesSettingsForm config={cfg} onSaved={onSaved} onDirtyChange={vi.fn()} />)

    await userEvent.selectOptions(screen.getByLabelText(/routing mode/i), 'legacy')
    await userEvent.click(screen.getByLabelText(/free-only fallback/i))
    const budgetFree = screen.getAllByLabelText(/allow free/i)[0]
    await userEvent.click(budgetFree)
    const budgetContext = screen.getByLabelText('budget minimum context')
    await userEvent.clear(budgetContext)
    await userEvent.type(budgetContext, '50000')

    await userEvent.click(screen.getByRole('button', { name: /^save$/i }))
    await waitFor(() => expect(api.updateConfig).toHaveBeenCalled())
    const patch = vi.mocked(api.updateConfig).mock.calls[0][0]
    expect(patch.routing_mode).toBe('legacy')
    expect(patch.fallback_free_only).toBe(true)
    expect(patch.model_selection?.budget.allow_free).toBe(true)
    expect(patch.model_selection?.budget.minimum_context).toBe(50000)
    expect(onSaved).toHaveBeenCalledWith(saved)
  })
})
