export function agentDetailPath(name: string) {
  return `/workspace/agents/${encodeURIComponent(name)}/details`;
}
