"use client";

import {
  BotIcon,
  FileTextIcon,
  MessageSquareIcon,
  Settings2Icon,
  Trash2Icon,
} from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { type ComponentProps, type ReactElement, useState } from "react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { useDeleteAgent } from "@/core/agents";
import type { Agent } from "@/core/agents";
import { agentDetailPath } from "@/core/agents/routes";
import { useI18n } from "@/core/i18n/hooks";
import { pathOfThread } from "@/core/threads/utils";
import { cn } from "@/lib/utils";

import { AgentSettingsDialog } from "./agent-settings-dialog";

interface AgentCardProps {
  agent: Agent;
  canEdit?: boolean;
  canDelete?: boolean;
  /** 是否显示「对话」入口（IAM 按钮码 deerflow.chats.new）；默认显示。 */
  canChat?: boolean;
}

/**
 * Reveals the full text in a tooltip ONLY when its trigger is actually clipped.
 * Clipping is measured on pointer enter against the trigger's own box, covering
 * both single-line `truncate` (width) and multi-line `line-clamp` (height), so
 * untruncated content never pops a redundant tooltip.
 */
function TruncatedTooltip({
  text,
  children,
}: {
  text: string;
  children: ReactElement;
}) {
  const [truncated, setTruncated] = useState(false);
  return (
    <Tooltip>
      <TooltipTrigger
        asChild
        onPointerEnter={(e) => {
          const el = e.currentTarget;
          setTruncated(
            el.scrollWidth > el.clientWidth ||
              el.scrollHeight > el.clientHeight,
          );
        }}
      >
        {children}
      </TooltipTrigger>
      {truncated && (
        <TooltipContent className="max-w-xs text-wrap break-words">
          {text}
        </TooltipContent>
      )}
    </Tooltip>
  );
}

/**
 * Long, user-controlled labels (agent model, skills, tool groups) that must
 * never break the card layout: width is capped to the parent and the text is
 * truncated with an ellipsis, with the full value revealed on hover.
 */
function TruncatedBadge({
  label,
  variant,
  className,
}: {
  label: string;
  variant: ComponentProps<typeof Badge>["variant"];
  className?: string;
}) {
  return (
    <TruncatedTooltip text={label}>
      <Badge
        variant={variant}
        className={cn("block max-w-full truncate", className)}
      >
        {label}
      </Badge>
    </TruncatedTooltip>
  );
}

export function AgentCard({
  agent,
  canEdit = true,
  canDelete = true,
  canChat = true,
}: AgentCardProps) {
  const displayName = agent.display_name?.length
    ? agent.display_name
    : agent.name;
  const { t } = useI18n();
  const router = useRouter();
  const deleteAgent = useDeleteAgent();
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const chatLabel = t.agents.chatWith(displayName);
  const settingsLabel = t.agents.settingsFor(displayName);
  const deleteLabel = t.agents.deleteFor(displayName);

  function handleChat() {
    router.push(pathOfThread("new", { agent_name: agent.name }));
  }

  // 确认框显示用户熟悉的展示名；删除请求仍使用稳定标识 agent.name。
  async function handleDelete() {
    if (!canDelete) {
      toast.error(t.agents.permissionRequired("agents:delete"));
      return;
    }
    try {
      await deleteAgent.mutateAsync(agent.name);
      toast.success(t.agents.deleteSuccess);
      setDeleteOpen(false);
    } catch {
      // 删除失败不将 owner 数据或存储异常详情显示在界面上。
      toast.error(t.agents.deleteFailed);
    }
  }

  return (
    <>
      <Card className="group flex flex-col transition-shadow hover:shadow-md">
        <CardHeader className="pb-3">
          <div className="flex min-w-0 items-start justify-between gap-2">
            <div className="flex min-w-0 items-center gap-2">
              <div className="bg-primary/10 text-primary flex h-9 w-9 shrink-0 items-center justify-center rounded-lg">
                <BotIcon className="h-5 w-5" />
              </div>
              <div className="min-w-0">
                <TruncatedTooltip text={displayName}>
                  <CardTitle className="truncate text-base">
                    <Link
                      href={agentDetailPath(agent.name)}
                      className="block truncate hover:underline"
                    >
                      {displayName}
                    </Link>
                  </CardTitle>
                </TruncatedTooltip>
                {agent.model && (
                  <TruncatedBadge
                    label={agent.model}
                    variant="secondary"
                    className="mt-0.5 text-xs"
                  />
                )}
              </div>
            </div>
          </div>
          {agent.description && (
            <TruncatedTooltip text={agent.description}>
              <CardDescription className="mt-2 line-clamp-2 text-sm">
                {agent.description}
              </CardDescription>
            </TruncatedTooltip>
          )}
        </CardHeader>

        {((agent.tool_groups?.length ?? 0) > 0 ||
          (agent.skills?.length ?? 0) > 0) && (
          <CardContent className="pt-0 pb-3">
            <div className="flex flex-wrap gap-1">
              {agent.tool_groups?.map((group) => (
                <TruncatedBadge
                  key={`tg:${group}`}
                  label={group}
                  variant="outline"
                  className="text-xs"
                />
              ))}
              {agent.skills?.map((skill) => (
                <TruncatedBadge
                  key={`sk:${skill}`}
                  label={skill}
                  variant="secondary"
                  className="text-xs"
                />
              ))}
            </div>
          </CardContent>
        )}

        <CardFooter className="mt-auto flex items-center justify-between gap-2 pt-3">
          <Button asChild size="sm" className="flex-1">
            <Link
              href={agentDetailPath(agent.name)}
              aria-label={t.agents.detailsFor(displayName)}
            >
              <FileTextIcon />
              {t.agents.details}
            </Link>
          </Button>
          {canChat && (
            <Button
              size="sm"
              variant="outline"
              aria-label={chatLabel}
              title={chatLabel}
              onClick={handleChat}
            >
              <MessageSquareIcon className="mr-1.5 h-3.5 w-3.5" />
              {t.agents.chat}
            </Button>
          )}
          {canEdit || canDelete ? (
            <div className="ml-auto flex gap-1">
              {canEdit ? (
                <Button
                  size="icon"
                  variant="ghost"
                  className="h-8 w-8 shrink-0"
                  onClick={() => setSettingsOpen(true)}
                  aria-label={settingsLabel}
                  title={settingsLabel}
                >
                  <Settings2Icon className="h-3.5 w-3.5" />
                </Button>
              ) : null}
              {canDelete ? (
                <Button
                  size="icon"
                  variant="ghost"
                  className="text-destructive hover:text-destructive h-8 w-8 shrink-0"
                  onClick={() => setDeleteOpen(true)}
                  aria-label={deleteLabel}
                  title={deleteLabel}
                >
                  <Trash2Icon className="h-3.5 w-3.5" />
                </Button>
              ) : null}
            </div>
          ) : null}
        </CardFooter>
      </Card>

      {/* Agent settings — mounted only while open so its form state always
          re-seeds from the latest agent props (avoids stale values on reopen). */}
      {settingsOpen && (
        <AgentSettingsDialog
          agent={agent}
          open={settingsOpen}
          onOpenChange={setSettingsOpen}
          canEdit={canEdit}
        />
      )}

      {/* Delete Confirm */}
      <Dialog
        open={deleteOpen}
        onOpenChange={(open) => {
          if (!open && !deleteAgent.isPending) setDeleteOpen(false);
        }}
      >
        <DialogContent
          showCloseButton={!deleteAgent.isPending}
          onEscapeKeyDown={(event) => {
            if (deleteAgent.isPending) event.preventDefault();
          }}
          onInteractOutside={(event) => {
            if (deleteAgent.isPending) event.preventDefault();
          }}
        >
          <DialogHeader>
            <DialogTitle>{t.agents.delete}</DialogTitle>
            <DialogDescription>
              {t.agents.deleteConfirm(displayName)}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setDeleteOpen(false)}
              disabled={deleteAgent.isPending}
            >
              {t.common.cancel}
            </Button>
            <Button
              variant="destructive"
              onClick={handleDelete}
              disabled={deleteAgent.isPending}
            >
              {deleteAgent.isPending ? t.common.loading : t.common.delete}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
