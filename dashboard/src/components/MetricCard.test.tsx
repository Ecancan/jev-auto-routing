import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { MetricCard } from './MetricCard'

describe('MetricCard', () => {
  it('renders label, value and subtext', () => {
    render(<MetricCard label="Model calls" value="1,234" sub="All time" />)
    expect(screen.getByText('Model calls')).toBeInTheDocument()
    expect(screen.getByText('1,234')).toBeInTheDocument()
    expect(screen.getByText('All time')).toBeInTheDocument()
  })

  it('applies the accent style only when requested', () => {
    render(<MetricCard label="Spend" value="$1.00" accent />)
    expect(screen.getByText('$1.00')).toHaveClass('metric-card__value--accent')
  })
})
