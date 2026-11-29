import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { SpendChart } from './SpendChart'
import type { DailyRow } from '../api/types'
import { isoDay } from '../lib/format'

describe('SpendChart', () => {
  it('shows an empty message when there is no reported spend', () => {
    render(<SpendChart daily={[]} />)
    expect(screen.getByText(/no reported spend/i)).toBeInTheDocument()
  })

  it('renders an accessible chart and a lower-bound caption when there is data', () => {
    const today = new Date()
    const rows: DailyRow[] = [{ day: isoDay(today), events: 2, known_cost: 4.5 }]
    render(<SpendChart daily={rows} />)
    expect(screen.getByRole('img')).toBeInTheDocument()
    expect(screen.getByText(/lower bound/i)).toBeInTheDocument()
  })
})
