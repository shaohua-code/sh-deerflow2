import { useQuery } from "@tanstack/react-query";
import { CopyIcon } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  createAgentApplicationToken,
  listAgentApplicationTokens,
  revokeAgentApplicationToken,
} from "@/core/agents";
import { useAuth } from "@/core/auth/AuthProvider";
import { PERMISSIONS } from "@/core/auth/permissions";
import { writeTextToClipboard } from "@/core/clipboard";
import { getBackendBaseURL } from "@/core/config";
import { useI18n } from "@/core/i18n/hooks";

const shellQuote = (value: string) =>
  "'" + value.replaceAll("'", "'\\''") + "'";
const psQuote = (value: string) => "'" + value.replaceAll("'", "''") + "'";

export function AgentApiExamples({
  name,
  canEdit,
  canRun,
}: {
  name: string;
  canEdit: boolean;
  canRun: boolean;
}) {
  const { t } = useI18n();
  const { user } = useAuth();
  const [label, setLabel] = useState("");
  const [secret, setSecret] = useState<{ id: string; token: string } | null>(
    null,
  );
  const [busy, setBusy] = useState(false);
  const tokens = useQuery({
    queryKey: ["agent-application-tokens", user?.id ?? null, name],
    queryFn: ({ signal }) => listAgentApplicationTokens(name, signal),
    enabled: canRun,
    retry: false,
  });
  const baseUrl =
    getBackendBaseURL() ||
    (typeof window === "undefined" ? "" : window.location.origin);
  const invokePath = `/api/agents/${encodeURIComponent(name)}/invoke`;
  const endpoint = `${baseUrl}${invokePath}`;
  const body = JSON.stringify({ message: t.agents.apiSamplePrompt });
  const curl = [
    `curl -X POST ${shellQuote(endpoint)}`,
    '-H "Authorization: Bearer $DEERFLOW_TOKEN"',
    "-H 'Content-Type: application/json'",
    `--data-raw ${shellQuote(body)}`,
  ].join(" \\" + "\n  ");
  const powershell = [
    `Invoke-RestMethod -Uri ${psQuote(endpoint)} -Method Post`,
    '-Headers @{ Authorization = "Bearer $env:DEERFLOW_TOKEN" }',
    `-ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes(${psQuote(body)}))`,
  ].join(" `\n  ");

  async function copy(value: string) {
    if (await writeTextToClipboard(value)) toast.success(t.agents.apiCopied);
    else toast.error(t.agents.apiCopyFailed);
  }

  async function issueToken() {
    if (!label.trim() || busy) return;
    setBusy(true);
    try {
      const created = await createAgentApplicationToken(name, label.trim());
      setSecret(created);
      setLabel("");
      await tokens.refetch();
    } catch {
      toast.error(t.agents.apiTokenCreateFailed);
    } finally {
      setBusy(false);
    }
  }

  async function revokeToken(id: string) {
    if (busy) return;
    setBusy(true);
    try {
      await revokeAgentApplicationToken(id);
      if (secret?.id === id) setSecret(null);
      await tokens.refetch();
    } catch {
      toast.error(t.agents.apiTokenRevokeFailed);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="min-w-0 space-y-4" aria-labelledby="agent-api-heading">
      <div className="space-y-1">
        <h2 id="agent-api-heading" className="text-base font-semibold">
          {t.agents.apiTitle}
        </h2>
        <p className="text-muted-foreground text-sm">{t.agents.apiIntro}</p>
      </div>
      <Tabs defaultValue="curl">
        <TabsList>
          <TabsTrigger value="curl">cURL</TabsTrigger>
          <TabsTrigger value="powershell">PowerShell</TabsTrigger>
        </TabsList>
        {(["curl", "powershell"] as const).map((mode) => {
          const command = mode === "curl" ? curl : powershell;
          return (
            <TabsContent key={mode} value={mode} className="min-w-0">
              <div className="bg-muted/60 overflow-hidden rounded-lg border">
                <div className="flex items-center justify-between gap-2 border-b px-3 py-2">
                  <code className="min-w-0 text-xs [overflow-wrap:anywhere]">
                    POST {invokePath}
                  </code>
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    onClick={() => void copy(command)}
                  >
                    <CopyIcon />
                    {t.agents.apiCopy}
                  </Button>
                </div>
                <pre className="overflow-x-auto p-4 text-xs leading-relaxed">
                  <code>{command}</code>
                </pre>
              </div>
            </TabsContent>
          );
        })}
      </Tabs>
      <p className="text-muted-foreground text-sm">{t.agents.apiWaitHint}</p>
      <div className="space-y-3 rounded-lg border p-4">
        <h3 className="text-sm font-medium">{t.agents.apiTokenTitle}</h3>
        {!canRun && (
          <p className="text-muted-foreground text-sm">
            {t.agents.permissionRequired(PERMISSIONS.RUNS_CREATE)}
          </p>
        )}
        {canRun && tokens.isPending && (
          <p role="status" className="text-muted-foreground text-sm">
            {t.common.loading}
          </p>
        )}
        {canRun && tokens.isError && (
          <div className="flex flex-wrap items-center gap-2">
            <p className="text-muted-foreground text-sm">
              {t.agents.apiTokenLoadFailed}
            </p>
            <Button
              variant="outline"
              size="sm"
              disabled={tokens.isFetching}
              onClick={() => void tokens.refetch()}
            >
              {t.agents.retry}
            </Button>
          </div>
        )}
        {canRun && tokens.data?.available === false && (
          <p className="text-muted-foreground text-sm">
            {t.agents.apiTokenUnavailable}
          </p>
        )}
        {canRun && canEdit && tokens.data?.available && (
          <>
            <p className="text-muted-foreground text-sm">
              {t.agents.apiTokenHint}
            </p>
            <form
              className="flex flex-col gap-2 sm:flex-row"
              onSubmit={(event) => {
                event.preventDefault();
                void issueToken();
              }}
            >
              <Input
                className="min-w-0"
                aria-label={t.agents.apiTokenName}
                placeholder={t.agents.apiTokenName}
                maxLength={128}
                value={label}
                onChange={(event) => setLabel(event.target.value)}
              />
              <Button
                type="submit"
                disabled={busy || !label.trim() || Boolean(secret)}
              >
                {t.agents.apiTokenCreate}
              </Button>
            </form>
          </>
        )}
        {canRun && canEdit && secret && (
          <div className="space-y-2 rounded-md border p-3">
            <p className="text-sm">{t.agents.apiTokenUsage}</p>
            <code className="block text-xs [overflow-wrap:anywhere] select-all">
              {secret.token}
            </code>
            <div className="flex flex-wrap gap-2">
              <Button
                size="sm"
                variant="outline"
                onClick={() => void copy(secret.token)}
              >
                {t.agents.apiTokenCopy}
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setSecret(null)}>
                {t.common.close}
              </Button>
            </div>
          </div>
        )}
        {canRun && Boolean(tokens.data?.tokens.length) && (
          <ul className="divide-y">
            {tokens.data?.tokens.map((token) => (
              <li
                key={token.id}
                className="flex items-center justify-between gap-2 py-2"
              >
                <div className="min-w-0 text-sm [overflow-wrap:anywhere]">
                  <p>{token.name}</p>
                  {token.expires_at && (
                    <time
                      className="text-muted-foreground text-xs"
                      dateTime={token.expires_at}
                    >
                      {t.agents.apiTokenExpires(
                        new Date(token.expires_at).toLocaleDateString(),
                      )}
                    </time>
                  )}
                </div>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={busy}
                  onClick={() => void revokeToken(token.id)}
                >
                  {t.agents.apiTokenRevoke}
                </Button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
