import { describe, expect, it } from 'vitest'
import { formatDayLabel, formatNumber, formatTimestamp, formatUsd, isoDay } from './format'

describe('format helpers', () => {
  it('formats numbers with thousands separators', () => {
    expect(formatNumber(12345)).toBe('12,345')
    expect(formatNumber(null)).toBe('0')
    expect(formatNumber(undefined)).toBe('0')
  })

  it('formats USD with cents and allows up to 6 fraction digits', () => {
    expect(formatUsd(1.5)).toBe('$1.50')
    expect(formatUsd(0.000123)).toBe('$0.000123')
    expect(formatUsd(null)).toBe('$0.00')
  })

  it('formats a unix timestamp as a readable date/time', () => {
    const formatted = formatTimestamp(1700000000)
    expect(formatted).toMatch(/\d/)
  })

  it('round-trips isoDay and formatDayLabel', () => {
    const day = isoDay(new Date(2024, 0, 15))
    expect(day).toBe('2024-01-15')
    expect(formatDayLabel(day)).toContain('15')
  })
})
