import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { EvolutionPanel } from './EvolutionPanel'
import type { EvolutionRow, EvolutionWindowStats } from '../api/types'

function windowStats(overrides: Partial<EvolutionWindowStats>): EvolutionWindowStats {
  return {
    accepted: 0,
    rejected_rework: 0,
    positive_reasoning: 0,
    unknown: 0,
    unattributed: 0,
    coverage: null,
    first_pass_rate: null,
    window_start: 0,
    window_end: 1000,
    ...overrides,
  }
}

function row(overrides: Partial<EvolutionRow>): EvolutionRow {
  return {
    provider: 'openrouter',
    model: 'm1',
    workload: 'coding',
    ...windowStats({}),
    prior_window: windowStats({}),
    delta_pp: null,
    min_sample: 4,
    ...overrides,
  }
}

describe('EvolutionPanel', () => {
  it('shows the empty state with no model rows', () => {
    render(<EvolutionPanel rows={[]} />)
    expect(screen.getByText('No evaluated answers yet')).toBeInTheDocument()
  })

  it('renders the gate-5 fixture: 75% rate, 40% coverage (4/10), +25 pp', () => {
    const rows = [
      row({
        accepted: 3,
        rejected_rework: 1,
        unknown: 6,
        coverage: 0.4,
        first_pass_rate: 0.75,
        prior_window: windowStats({ accepted: 2, rejected_rework: 2, coverage: 1, first_pass_rate: 0.5 }),
        delta_pp: 25,
      }),
    ]
    render(<EvolutionPanel rows={rows} />)
    expect(screen.getByText('75%')).toBeInTheDocument()
    expect(screen.getByText('40% (4/10)')).toBeInTheDocument()
    expect(screen.getByText('3 / 1')).toBeInTheDocument()
    expect(screen.getByText('+25 pp')).toBeInTheDocument()
  })

  it('renders a negative delta chip in the danger style', () => {
    const rows = [row({ accepted: 1, rejected_rework: 3, first_pass_rate: 0.25, delta_pp: -10 })]
    render(<EvolutionPanel rows={rows} />)
    const chip = screen.getByText('-10 pp')
    expect(chip).toHaveClass('pill--error')
  })

  it('renders a neutral dash for a zero delta', () => {
    const rows = [row({ accepted: 2, rejected_rework: 2, first_pass_rate: 0.5, delta_pp: 0 })]
    render(<EvolutionPanel rows={rows} />)
    expect(screen.getByText('—')).toBeInTheDocument()
  })

  it('renders "no verdicts yet" literally when first_pass_rate is null', () => {
    const rows = [row({ unknown: 5, first_pass_rate: null, coverage: 0 })]
    render(<EvolutionPanel rows={rows} />)
    expect(screen.getByText('no verdicts yet')).toBeInTheDocument()
    expect(screen.queryByText(/0 pp/)).not.toBeInTheDocument()
  })

  it('renders "insufficient data" literally when delta_pp is null, never "0 pp"', () => {
    const rows = [row({ accepted: 1, rejected_rework: 1, first_pass_rate: 0.5, delta_pp: null })]
    render(<EvolutionPanel rows={rows} />)
    expect(screen.getByText('insufficient data')).toBeInTheDocument()
    expect(screen.queryByText(/^0 pp$/)).not.toBeInTheDocument()
  })

  it('excludes the unattributed bucket from model rows and notes its total', () => {
    const rows = [
      row({}),
      row({
        provider: 'unattributed',
        model: 'unattributed',
        workload: 'unattributed',
        unattributed: 7,
        first_pass_rate: null,
        coverage: null,
      }),
    ]
    render(<EvolutionPanel rows={rows} />)
    expect(screen.queryByText(/unattributed \/ unattributed/)).not.toBeInTheDocument()
    expect(screen.getByText(/7 delivered answers this window could not be attributed/)).toBeInTheDocument()
  })

  it('always shows the selective-feedback footnote', () => {
    render(<EvolutionPanel rows={[row({})]} />)
    expect(
      screen.getByText(/feedback coverage is selective and these rates are not a universal quality score/i),
    ).toBeInTheDocument()
  })
})
