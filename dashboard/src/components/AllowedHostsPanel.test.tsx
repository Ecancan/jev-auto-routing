import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { AllowedHostsPanel } from './AllowedHostsPanel'
import { parseHosts, validateHosts } from './allowedHosts'
import { api } from '../api/client'
import type { RouterConfig } from '../api/types'

const base = { decision_model: 'm', min_confidence: 0.5, premium_enabled: false, minimum_openrouter_balance_usd: 1, routes: {} } as RouterConfig

describe('host validation', () => {
  it('parses lines and commas', () => {
    expect(parseHosts('a.ts.net\n b.ts.net, c.ts.net ')).toEqual(['a.ts.net', 'b.ts.net', 'c.ts.net'])
  })
  it('rejects wildcards, ports, IPs, uppercase and duplicates', () => {
    for (const bad of ['*.ts.net', 'a.ts.net:443', '10.0.0.1', 'A.ts.net', 'nodots']) {
      expect(validateHosts([bad])).not.toBeNull()
    }
    expect(validateHosts(['a.ts.net', 'a.ts.net'])).toMatch(/duplicate/i)
    expect(validateHosts(['jev-mac.tail1234.ts.net'])).toBeNull()
  })
})

describe('AllowedHostsPanel', () => {
  beforeEach(() => vi.restoreAllMocks())

  it('saves a valid list and shows confirmation', async () => {
    const saved = { ...base, allowed_hosts: ['jev-mac.tail1234.ts.net'] }
    const spy = vi.spyOn(api, 'updateConfig').mockResolvedValue({ status: 'updated', config: saved })
    const onSaved = vi.fn()
    render(<AllowedHostsPanel config={base} onSaved={onSaved} />)
    await userEvent.type(screen.getByLabelText(/allowed host names/i), 'jev-mac.tail1234.ts.net')
    await userEvent.click(screen.getByRole('button', { name: /save allowed hosts/i }))
    expect(spy).toHaveBeenCalledWith({ allowed_hosts: ['jev-mac.tail1234.ts.net'] })
    expect(onSaved).toHaveBeenCalledWith(saved)
    expect(await screen.findByRole('status')).toHaveTextContent(/saved/i)
  })

  it('blocks invalid names without calling the API', async () => {
    const spy = vi.spyOn(api, 'updateConfig')
    render(<AllowedHostsPanel config={base} onSaved={vi.fn()} />)
    await userEvent.type(screen.getByLabelText(/allowed host names/i), '*.ts.net')
    await userEvent.click(screen.getByRole('button', { name: /save allowed hosts/i }))
    expect(spy).not.toHaveBeenCalled()
    expect(await screen.findByRole('alert')).toHaveTextContent(/not a lowercase DNS name/i)
  })
})
