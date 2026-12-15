"use client";

import {
  ArrowLeftIcon,
  BotIcon,
  MessageSquareIcon,
  Settings2Icon,
} from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { useAgent } from "@/core/agents";
import { GatewayApiError } from "@/core/api/errors";
import { useAuth } from "@/core/auth/AuthProvider";
import { hasPermission, PERMISSIONS } from "@/core/auth/permissions";
import { useI18n } from "@/core/i18n/hooks";
import { pathOfThread } from "@/core/threads/utils";
import { useIamButton } from "@/product/hooks";
import { IAM_BUTTON_CODES } from "@/product/iam-resources";

import { AgentApiExamples } from "./agent-api-examples";
import { AgentSettingsDialog } from "./agent-settings-dialog";

export function AgentDetails({ name }: { name: string }) {
  const { t } = useI18n();
  const { user } = useAuth();
  const canRead = hasPermission(user, PERMISSIONS.AGENTS_READ);
  const canEdit = hasPermission(user, PERMISSIONS.AGENTS_WRITE);
  const iamCanChat = useIamButton(IAM_BUTTON_CODES.chatCreate);
  const canRun = hasPermission(user, PERMISSIONS.RUNS_CREATE);
  const canChat = iamCanChat && canRun;
  const validName = /^[A-Za-z0-9-]+$/.test(name);
  const { agent, error, isLoading, isFetching, refetch } = useAgent(
    name,
    validName && canRead,
  );
  const [settingsOpen, setSettingsOpen] = useState(false);
  const notFound =
    !validName || (error instanceof GatewayApiError && error.status === 404);

  return (
    <main className="size-full overflow-y-auto">
      <div className="mx-auto max-w-6xl space-y-8 px-4 py-5 sm:px-6 sm:py-7">
        <Button asChild size="sm" variant="ghost" className="-ml-2">
          <Link href="/workspace/agents">
            <ArrowLeftIcon />
            {t.agents.backToGallery}
          </Link>
        </Button>
        {!canRead || notFound || (error && !agent) ? (
          <div className="space-y-3 rounded-lg border p-5" role="alert">
            <p className="font-medium">
              {!canRead
                ? t.agents.permissionRequired(PERMISSIONS.AGENTS_READ)
                : notFound
                  ? t.agents.detailsNotFound
                  : t.agents.detailsLoadFailed}
            </p>
            {canRead && !notFound && (
              <Button
                variant="outline"
                size="sm"
                disabled={isFetching}
                onClick={() => void refetch()}
              >
                {isFetching ? t.agents.retrying : t.agents.retry}
              </Button>
            )}
          </div>
        ) : isLoading || !agent ? (
          <p className="text-muted-foreground text-sm" role="status">
            {t.common.loading}
          </p>
        ) : (
          <>
            <header className="flex flex-wrap items-start justify-between gap-4 border-b pb-6">
              <div className="flex min-w-0 items-start gap-3">
                <div className="bg-primary/10 text-primary flex size-11 shrink-0 items-center justify-center rounded-lg">
                  <BotIcon aria-hidden="true" className="size-5" />
                </div>
                <div className="min-w-0">
                  <h1 className="text-2xl font-semibold tracking-tight [overflow-wrap:anywhere]">
                    {agent.display_name?.trim()
                      ? agent.display_name
                      : agent.name}
                  </h1>
                  {agent.description && (
                    <p className="text-muted-foreground mt-1 max-w-prose text-sm [overflow-wrap:anywhere] whitespace-pre-wrap">
                      {agent.description}
                    </p>
                  )}
                </div>
              </div>
              <div className="flex flex-wrap gap-2">
                {canChat && (
                  <Button asChild variant="outline">
                    <Link
                      href={pathOfThread("new", { agent_name: agent.name })}
                    >
                      <MessageSquareIcon />
                      {t.agents.startChatting}
                    </Link>
                  </Button>
                )}
                {canEdit && (
                  <Button onClick={() => setSettingsOpen(true)}>
                    <Settings2Icon />
                    {t.agents.detailsEdit}
                  </Button>
                )}
              </div>
            </header>
            <div className="grid min-w-0 gap-8 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)] lg:gap-10">
              <section
                className="min-w-0 space-y-4"
                aria-labelledby="agent-details-heading"
              >
                <h2
                  id="agent-details-heading"
                  className="text-base font-semibold"
                >
                  {t.agents.detailsConfiguration}
                </h2>
                <dl className="divide-y rounded-lg border px-4 text-sm">
                  <div className="space-y-1 py-3">
                    <dt className="text-muted-foreground">
                      {t.agents.detailsIdentifier}
                    </dt>
                    <dd>
                      <code className="text-xs [overflow-wrap:anywhere]">
                        {agent.name}
                      </code>
                    </dd>
                  </div>
                  <div className="space-y-1 py-3">
                    <dt className="text-muted-foreground">
                      {t.agents.settingsModel}
                    </dt>
                    <dd className="[overflow-wrap:anywhere]">
                      {agent.model ?? t.agents.settingsModelDefault}
                    </dd>
                  </div>
                  <div className="space-y-1 py-3">
                    <dt className="text-muted-foreground">
                      {t.agents.settingsSkills}
                    </dt>
                    <dd className="[overflow-wrap:anywhere]">
                      {agent.skills == null
                        ? t.agents.settingsAllSkills
                        : agent.skills.length
                          ? agent.skills.join(", ")
                          : t.agents.detailsNoSkills}
                    </dd>
                  </div>
                  {(
                    [
                      [t.agents.toolGroupsTitle, agent.tool_groups],
                      [t.agents.mcpServersTitle, agent.mcp_servers],
                      [
                        t.settings.subagents.bindingTitle,
                        agent.allowed_subagents,
                      ],
                    ] as const
                  ).map(([title, selection]) => (
                    <div key={title} className="space-y-1 py-3">
                      <dt className="text-muted-foreground">{title}</dt>
                      <dd className="[overflow-wrap:anywhere]">
                        {selection == null
                          ? t.agents.capabilityInherit
                          : selection.join(", ") || t.agents.capabilityNone}
                      </dd>
                    </div>
                  ))}
                  <div className="space-y-1 py-3">
                    <dt className="text-muted-foreground">
                      {t.agents.knowledgeTitle}
                    </dt>
                    <dd>{t.agents.knowledgeStatus}</dd>
                  </div>
                  <div className="space-y-1 py-3">
                    <dt className="text-muted-foreground">
                      {t.agents.detailsInstructions}
                    </dt>
                    <dd className="max-h-64 overflow-y-auto [overflow-wrap:anywhere] whitespace-pre-wrap">
                      {agent.soul?.trim()
                        ? agent.soul
                        : t.agents.detailsEmptyInstructions}
                    </dd>
                  </div>
                </dl>
              </section>
              <AgentApiExamples
                key={JSON.stringify([user?.id, agent.name])}
                name={agent.name}
                canEdit={canEdit}
                canRun={canRun}
              />
            </div>
            {settingsOpen && canEdit && (
              <AgentSettingsDialog
                agent={agent}
                open={settingsOpen}
                onOpenChange={setSettingsOpen}
                canEdit={canEdit}
              />
            )}
          </>
        )}
      </div>
    </main>
  );
}
