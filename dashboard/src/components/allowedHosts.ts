export const HOSTNAME_RE = /^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$/
export const MAX_ALLOWED_HOSTS = 20

export function parseHosts(text: string): string[] {
  return text
    .split(/[\s,]+/)
    .map((entry) => entry.trim())
    .filter(Boolean)
}

export function validateHosts(hosts: string[]): string | null {
  if (hosts.length > MAX_ALLOWED_HOSTS) return `At most ${MAX_ALLOWED_HOSTS} names.`
  for (const host of hosts) {
    if (!HOSTNAME_RE.test(host)) {
      return `"${host}" is not a lowercase DNS name (no wildcard, port or IP address).`
    }
  }
  if (new Set(hosts).size !== hosts.length) return 'Remove duplicate names.'
  return null
}
