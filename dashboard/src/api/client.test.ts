import { afterEach, describe, expect, it, vi } from 'vitest'
import { api, ApiError } from './client'

describe('api client', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('parses a successful JSON response', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        json: async () => ({ totals: { calls: 3 } }),
      }),
    )
    const result = await api.stats()
    expect(result).toEqual({ totals: { calls: 3 } })
  })

  it('throws ApiError with the server message on a 401', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 401,
        json: async () => ({ error: { message: 'Sign in with local proxy token' } }),
      }),
    )
    await expect(api.config()).rejects.toMatchObject({
      name: 'ApiError',
      status: 401,
      message: 'Sign in with local proxy token',
    })
  })

  it('falls back to a generic message when the error body has no message', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 500,
        json: async () => ({}),
      }),
    )
    await expect(api.integrationsStatus()).rejects.toMatchObject({ status: 500 })
  })

  it('wraps a network failure as a status-0 ApiError', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))
    const error = await api.stats().catch((e) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect(error.status).toBe(0)
  })

  it('signs in with e-mail and password, never a token', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => ({ email: 'ops@example.com' }) })
    vi.stubGlobal('fetch', fetchMock)
    await api.signIn('ops@example.com', 'correct-horse')
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/session',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ email: 'ops@example.com', password: 'correct-horse' }),
      }),
    )
  })

  it('changes the password with current and new values', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => ({ status: 'password_changed' }) })
    vi.stubGlobal('fetch', fetchMock)
    await api.changePassword('old-password', 'new-password-1')
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/account/password',
      expect.objectContaining({ body: JSON.stringify({ current_password: 'old-password', new_password: 'new-password-1' }) }),
    )
  })

  it('never sends a body on GET-style reads', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => ({}) })
    vi.stubGlobal('fetch', fetchMock)
    await api.stats()
    const [, init] = fetchMock.mock.calls[0]
    expect(init.method).toBe('GET')
    expect(init.body).toBeUndefined()
  })

  it('GETs /api/evolution and returns the rows shape unchanged', async () => {
    const body = {
      rows: [
        {
          provider: 'openrouter',
          model: 'm1',
          workload: 'coding',
          accepted: 3,
          rejected_rework: 1,
          positive_reasoning: 0,
          unknown: 6,
          unattributed: 0,
          coverage: 0.4,
          first_pass_rate: 0.75,
          window_start: 0,
          window_end: 1000,
          prior_window: {
            accepted: 2,
            rejected_rework: 2,
            positive_reasoning: 0,
            unknown: 0,
            unattributed: 0,
            coverage: 1,
            first_pass_rate: 0.5,
            window_start: -1000,
            window_end: 0,
          },
          delta_pp: 25,
          min_sample: 4,
        },
      ],
    }
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => body })
    vi.stubGlobal('fetch', fetchMock)
    const result = await api.evolution()
    expect(fetchMock).toHaveBeenCalledWith('/api/evolution', expect.objectContaining({ method: 'GET' }))
    expect(result).toEqual(body)
  })

  it('rejects api.evolution with a 401 ApiError when signed out', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 401,
        json: async () => ({ error: { message: 'Sign in with local proxy token' } }),
      }),
    )
    await expect(api.evolution()).rejects.toMatchObject({ status: 401, message: 'Sign in with local proxy token' })
  })
})
