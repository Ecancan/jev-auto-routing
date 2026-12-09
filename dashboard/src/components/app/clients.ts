const HARNESS_LABELS: Record<string, string> = {
  hermes: 'Hermes',
  opencode: 'OpenCode',
  'claude-code': 'Claude Code',
  codex: 'Codex',
  'python-openai': 'OpenAI SDK (Python)',
  'js-openai': 'OpenAI SDK (JS)',
  'ai-sdk': 'AI SDK',
  curl: 'curl',
}

export const harnessLabel = (name: string) => (name ? (HARNESS_LABELS[name] ?? name) : 'Unknown client')
export const machineLabel = (name: string) => name || 'Unknown machine'
