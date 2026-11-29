import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { ActivityLogTable } from './ActivityLogTable'
import type { RecentEvent } from '../api/types'

function event(overrides: Partial<RecentEvent>): RecentEvent {
  return {
    ts: 1700000000,
    session: 'abc',
    kind: 'inference',
    provider: 'openrouter',
    model: 'deepseek/deepseek-v3.2',
    workload: 'chat',
    status: 'complete',
    reason: '',
    model_reason: '',
    route: 'budget',
    input_tokens: 100,
    output_tokens: 50,
    cost_usd: 0.002,
    cost_basis: 'reported',
    access_mode: 'api',
    ...overrides,
  }
}

describe('ActivityLogTable', () => {
  it('shows an empty state with no events', () => {
    render(<ActivityLogTable events={[]} />)
    expect(screen.getByText(/no calls recorded yet/i)).toBeInTheDocument()
  })

  it('filters rows by kind', async () => {
    const events = [
      event({ model: 'budget-model', kind: 'inference' }),
      event({ model: 'decision-model', kind: 'decision', provider: 'opencode-go' }),
    ]
    render(<ActivityLogTable events={events} />)
    expect(screen.getAllByRole('row')).toHaveLength(3) // header + 2 rows

    await userEvent.selectOptions(screen.getByLabelText(/kind/i), 'decision')
    const rows = screen.getAllByRole('row')
    expect(rows).toHaveLength(2)
    expect(within(rows[1]).getByText(/decision-model/)).toBeInTheDocument()
  })

  it('filters rows by provider', async () => {
    const events = [event({ provider: 'openrouter' }), event({ provider: 'opencode-go', model: 'other-model' })]
    render(<ActivityLogTable events={events} />)
    await userEvent.selectOptions(screen.getByLabelText(/provider/i), 'opencode-go')
    expect(screen.getAllByRole('row')).toHaveLength(2)
  })

  it('renders an em dash for a null cost', () => {
    render(<ActivityLogTable events={[event({ cost_usd: null })]} />)
    const costCells = screen.getAllByText('—').filter((el) => el.tagName === 'TD')
    expect(costCells.length).toBeGreaterThan(0)
  })
})
