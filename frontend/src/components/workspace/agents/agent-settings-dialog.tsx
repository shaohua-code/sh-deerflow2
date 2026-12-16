"use client";

import { ChevronRightIcon } from "lucide-react";
import { useId, useMemo, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { useAgentCapabilityCatalog, useUpdateAgent } from "@/core/agents";
import type { Agent, ReasoningEffort } from "@/core/agents";
import { GatewayApiError } from "@/core/api/errors";
import { useAuth } from "@/core/auth/AuthProvider";
import { hasPermission, PERMISSIONS } from "@/core/auth/permissions";
import { useI18n } from "@/core/i18n/hooks";
import { useModels } from "@/core/models/hooks";
import { useSkills } from "@/core/skills/hooks";
import { useSubagents } from "@/core/subagents";

import {
  allowedSubagentsToSelection,
  DEFAULT_MODEL_VALUE,
  INHERIT_VALUE,
  MAX_AGENT_OUTPUT_TOKENS,
  parseAgentModelSettingsDraft,
  resolveEffectiveModel,
  selectionToAllowedSubagents,
  selectionToThinkingEnabled,
  type SubagentAccessSelection,
  type ThinkingSelection,
  thinkingEnabledToSelection,
} from "./agent-settings-dialog-helpers";

const REASONING_EFFORTS: ReasoningEffort[] = ["low", "medium", "high"];

function selectionsMatch(left: string[] | null, right: string[] | null) {
  return (
    left?.length === right?.length &&
    !left?.some((name) => !right?.includes(name))
  );
}

function AgentCapabilitySelection({
  title,
  description,
  available,
  selected,
  onChange,
  disabled,
}: {
  title: string;
  description: string;
  available: string[];
  selected: string[] | null;
  onChange: (value: string[] | null) => void;
  disabled: boolean;
}) {
  const { t } = useI18n();
  const names = [...new Set([...available, ...(selected ?? [])])];
  return (
    <fieldset className="space-y-2" disabled={disabled}>
      <legend className="text-sm font-medium">{title}</legend>
      <p className="text-muted-foreground text-xs">{description}</p>
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={selected === null}
          onChange={(event) =>
            onChange(event.target.checked ? null : [...available])
          }
        />
        {t.agents.capabilityInherit}
      </label>
      {selected !== null && (
        <div className="grid gap-2 rounded-md border p-3">
          {names.length === 0 && (
            <p className="text-muted-foreground text-xs">
              {t.agents.capabilityEmpty}
            </p>
          )}
          {names.map((name) => (
            <label
              key={name}
              className="flex items-start gap-2 text-sm [overflow-wrap:anywhere]"
            >
              <input
                type="checkbox"
                className="mt-1"
                checked={selected.includes(name)}
                onChange={(event) =>
                  onChange(
                    event.target.checked
                      ? [...selected, name]
                      : selected.filter((item) => item !== name),
                  )
                }
              />
              <span>
                {name}
                {!available.includes(name) && (
                  <span className="text-muted-foreground block text-xs">
                    {t.agents.capabilityUnavailable}
                  </span>
                )}
              </span>
            </label>
          ))}
        </div>
      )}
    </fieldset>
  );
}

interface AgentSettingsDialogProps {
  agent: Agent;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  canEdit?: boolean;
}

function AgentSkillSelection({
  selected,
  onChange,
  disabled,
}: {
  selected: string[] | null;
  onChange: (skills: string[] | null) => void;
  disabled: boolean;
}) {
  const { t } = useI18n();
  const { skills, isLoading, error, refetch } = useSkills();
  const enabledNames = skills
    .filter((skill) => skill.enabled)
    .map(({ name }) => name);
  const names = [...new Set([...enabledNames, ...(selected ?? [])])];
  return (
    <fieldset
      disabled={disabled || isLoading}
      className="space-y-2 border-t pt-4"
    >
      <legend className="sr-only">{t.agents.settingsSkills}</legend>
      <p className="text-sm font-medium">{t.agents.settingsSkills}</p>
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={selected === null}
          disabled={Boolean(error)}
          onChange={(event) =>
            onChange(event.target.checked ? null : enabledNames)
          }
        />
        {t.agents.settingsAllSkills}
      </label>
      {isLoading && (
        <p role="status" className="text-sm">
          {t.common.loading}
        </p>
      )}
      {error ? (
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={() => void refetch()}
        >
          {t.agents.settingsSkillsRetry}
        </Button>
      ) : (
        selected !== null && (
          <div className="max-h-48 space-y-2 overflow-y-auto rounded-md border p-3">
            {names.length === 0 && (
              <p className="text-muted-foreground text-sm">
                {t.agents.settingsNoSkills}
              </p>
            )}
            {names.map((name) => (
              <label key={name} className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={selected.includes(name)}
                  onChange={(event) =>
                    onChange(
                      event.target.checked
                        ? [...selected, name]
                        : selected.filter((item) => item !== name),
                    )
                  }
                />
                {enabledNames.includes(name)
                  ? name
                  : t.agents.settingsUnavailableSkill(name)}
              </label>
            ))}
          </div>
        )
      )}
    </fieldset>
  );
}

type AgentSettingsDraft = {
  displayName: string;
  description: string;
  soul: string;
  model: string;
  temperature: string;
  maxTokens: string;
  thinking: ThinkingSelection;
  reasoningEffort: string;
  subagentAccess: SubagentAccessSelection;
  selectedSubagents: string[];
};

function createAgentSettingsDraft(agent: Agent): AgentSettingsDraft {
  return {
    displayName: agent.display_name ?? "",
    description: agent.description,
    soul: agent.soul ?? "",
    model: agent.model ?? DEFAULT_MODEL_VALUE,
    temperature:
      agent.model_settings?.temperature != null
        ? String(agent.model_settings.temperature)
        : "",
    maxTokens:
      agent.model_settings?.max_tokens != null
        ? String(agent.model_settings.max_tokens)
        : "",
    thinking: thinkingEnabledToSelection(agent.thinking_enabled),
    reasoningEffort: agent.reasoning_effort ?? INHERIT_VALUE,
    subagentAccess: allowedSubagentsToSelection(agent.allowed_subagents),
    selectedSubagents: agent.allowed_subagents ?? [],
  };
}

function agentSettingsDraftsMatch(
  left: AgentSettingsDraft,
  right: AgentSettingsDraft,
) {
  return (
    left.displayName === right.displayName &&
    left.description === right.description &&
    left.soul === right.soul &&
    left.model === right.model &&
    left.temperature === right.temperature &&
    left.maxTokens === right.maxTokens &&
    left.thinking === right.thinking &&
    left.reasoningEffort === right.reasoningEffort &&
    left.subagentAccess === right.subagentAccess &&
    left.selectedSubagents.length === right.selectedSubagents.length &&
    left.selectedSubagents.every((name) =>
      right.selectedSubagents.includes(name),
    )
  );
}

/**
 * 编辑自定义智能体的展示名和模型行为；保存请求写入稳定标识 agent.name，
 * 模型、温度、输出上限与推理设置从下一次运行开始生效。
 */
export function AgentSettingsDialog({
  agent,
  open,
  onOpenChange,
  canEdit = true,
}: AgentSettingsDialogProps) {
  const { t } = useI18n();
  const { user } = useAuth();
  const canReadSubagents = hasPermission(user, PERMISSIONS.SUBAGENTS_READ);
  const canReadSkills = hasPermission(user, PERMISSIONS.SKILLS_READ);
  const catalog = useAgentCapabilityCatalog(
    open && canEdit && hasPermission(user, PERMISSIONS.AGENTS_READ),
  );
  const {
    models,
    error: modelsError,
    isFetching: modelsFetching,
    refetch: refetchModels,
  } = useModels();
  const {
    subagents,
    error: subagentsError,
    isFetching: subagentsFetching,
    refetch: refetchSubagents,
  } = useSubagents(canReadSubagents);
  const subagentDescriptionId = useId();
  const updateAgent = useUpdateAgent();
  // AgentCard 只在弹窗打开时挂载本组件，初始快照不会被后台刷新覆盖。
  const [initialDraft] = useState<AgentSettingsDraft>(() =>
    createAgentSettingsDraft(agent),
  );
  const [initialRevision] = useState(agent.revision);
  const [initialSkills] = useState(agent.skills ?? null);
  const [initialGroups] = useState(agent.tool_groups ?? null);
  const [initialMcp] = useState(agent.mcp_servers ?? null);
  const [groups, setGroups] = useState(initialGroups);
  const [mcpServers, setMcpServers] = useState(initialMcp);
  const [saveConflict, setSaveConflict] = useState(false);
  const [displayName, setDisplayName] = useState(initialDraft.displayName);
  const [description, setDescription] = useState(initialDraft.description);
  const [soul, setSoul] = useState(initialDraft.soul);
  const [selectedSkills, setSelectedSkills] = useState(initialSkills);
  const [model, setModel] = useState(initialDraft.model);
  const [temperature, setTemperature] = useState(initialDraft.temperature);
  const [maxTokens, setMaxTokens] = useState(initialDraft.maxTokens);
  const [thinking, setThinking] = useState(initialDraft.thinking);
  const [reasoningEffort, setReasoningEffort] = useState(
    initialDraft.reasoningEffort,
  );
  const [subagentAccess, setSubagentAccess] = useState<SubagentAccessSelection>(
    initialDraft.subagentAccess,
  );
  const [selectedSubagents, setSelectedSubagents] = useState<string[]>(
    initialDraft.selectedSubagents,
  );
  const [confirmingDiscard, setConfirmingDiscard] = useState(false);
  const currentDraft: AgentSettingsDraft = {
    displayName,
    description,
    soul,
    model,
    temperature,
    maxTokens,
    thinking,
    reasoningEffort,
    subagentAccess,
    selectedSubagents,
  };
  const skillsChanged =
    canReadSkills && !selectionsMatch(selectedSkills, initialSkills);
  const groupsChanged = !selectionsMatch(groups, initialGroups);
  const mcpChanged = !selectionsMatch(mcpServers, initialMcp);
  const hasUnsavedChanges =
    skillsChanged ||
    groupsChanged ||
    mcpChanged ||
    !agentSettingsDraftsMatch(currentDraft, initialDraft);

  // 只有模型目录明确声明能力时才显示思考/推理控件；目录不可用时保存其他字段
  // 必须保留原值，不能把“未知”误当成“不支持”并清空配置。
  const selectedModel = useMemo(
    () => resolveEffectiveModel(models, model),
    [models, model],
  );
  const hasSelectedModelMetadata = selectedModel !== undefined;
  const supportsThinking = selectedModel?.supports_thinking ?? false;
  const supportsReasoningEffort =
    selectedModel?.supports_reasoning_effort ?? false;
  const selectableSubagents = useMemo(
    () =>
      Array.from(
        new Map(
          subagents
            .filter((item) => item.enabled && !item.conflict)
            .map((item) => [item.name, item]),
        ).values(),
      ),
    [subagents],
  );
  const missingSubagents = useMemo(() => {
    // 首次读取失败时没有可信目录，不能把现有绑定误报为已删除。
    if (!canReadSubagents || (subagentsError && subagents.length === 0)) {
      return [];
    }
    const selectableNames = new Set(
      selectableSubagents.map((item) => item.name),
    );
    return selectedSubagents.filter((name) => !selectableNames.has(name));
  }, [
    selectableSubagents,
    selectedSubagents,
    subagents.length,
    subagentsError,
    canReadSubagents,
  ]);

  function requestClose() {
    if (updateAgent.isPending) return;
    if (hasUnsavedChanges) {
      setConfirmingDiscard(true);
      return;
    }
    onOpenChange(false);
  }

  async function handleSave() {
    if (!canEdit) {
      toast.error(t.agents.permissionRequired(PERMISSIONS.AGENTS_WRITE));
      return;
    }
    if ([...displayName.trim()].length > 100) {
      toast.error(t.agents.settingsDisplayNameTooLong);
      return;
    }
    const parsedSettings = parseAgentModelSettingsDraft({
      temperature,
      maxTokens,
    });
    if (!parsedSettings.ok) {
      toast.error(
        parsedSettings.error === "temperature"
          ? t.agents.settingsInvalidTemperature
          : t.agents.settingsInvalidMaxTokens,
      );
      return;
    }

    try {
      await updateAgent.mutateAsync({
        name: agent.name,
        request: {
          ...(initialRevision ? { revision: initialRevision } : {}),
          ...(displayName !== initialDraft.displayName
            ? { display_name: displayName.trim() || null }
            : {}),
          ...(description !== initialDraft.description
            ? { description: description.trim() }
            : {}),
          ...(soul !== initialDraft.soul ? { soul } : {}),
          ...(skillsChanged ? { skills: selectedSkills } : {}),
          ...(groupsChanged ? { tool_groups: groups } : {}),
          ...(mcpChanged ? { mcp_servers: mcpServers } : {}),
          ...(model !== initialDraft.model
            ? { model: model === DEFAULT_MODEL_VALUE ? null : model }
            : {}),
          ...(temperature !== initialDraft.temperature ||
          maxTokens !== initialDraft.maxTokens
            ? { model_settings: parsedSettings.modelSettings }
            : {}),
          ...(hasSelectedModelMetadata &&
          (thinking !== initialDraft.thinking ||
            (model !== initialDraft.model && !supportsThinking))
            ? {
                thinking_enabled: supportsThinking
                  ? selectionToThinkingEnabled(thinking)
                  : null,
              }
            : {}),
          ...(hasSelectedModelMetadata &&
          (reasoningEffort !== initialDraft.reasoningEffort ||
            (model !== initialDraft.model && !supportsReasoningEffort))
            ? {
                reasoning_effort:
                  supportsReasoningEffort && reasoningEffort !== INHERIT_VALUE
                    ? (reasoningEffort as ReasoningEffort)
                    : null,
              }
            : {}),
          // 没有独立的目录读取权限时保留原绑定，不把不可见目录写成空白名单。
          ...(canReadSubagents &&
          (subagentAccess !== initialDraft.subagentAccess ||
            selectedSubagents.length !==
              initialDraft.selectedSubagents.length ||
            selectedSubagents.some(
              (name) => !initialDraft.selectedSubagents.includes(name),
            ))
            ? {
                allowed_subagents: selectionToAllowedSubagents(
                  subagentAccess,
                  selectedSubagents,
                ),
              }
            : {}),
        },
      });
      toast.success(t.agents.settingsSaved);
      onOpenChange(false);
    } catch (error) {
      if (
        error instanceof GatewayApiError &&
        error.status === 409 &&
        error.message === "agent_revision_conflict"
      ) {
        setSaveConflict(true);
        return;
      }
      // 配置写入异常保留在诊断渠道，用户只看到本地化提示。
      toast.error(t.agents.settingsSaveFailed);
    }
  }

  return (
    <>
      <Dialog
        open={open}
        onOpenChange={(nextOpen) => {
          if (!nextOpen) requestClose();
        }}
      >
        <DialogContent
          className="inset-0 m-auto h-fit max-h-[calc(100dvh-2rem)] translate-none grid-rows-[auto_minmax(0,1fr)_auto] overflow-clip"
          showCloseButton={!updateAgent.isPending}
          onEscapeKeyDown={(event) => {
            if (updateAgent.isPending) event.preventDefault();
          }}
          onInteractOutside={(event) => {
            if (updateAgent.isPending) event.preventDefault();
          }}
        >
          <DialogHeader className="pr-6">
            <DialogTitle>{t.agents.settingsTitle}</DialogTitle>
            <DialogDescription>
              {t.agents.settingsDescription}
            </DialogDescription>
            {!canEdit && (
              <p className="text-destructive text-sm" role="alert">
                {t.agents.permissionRequired(PERMISSIONS.AGENTS_WRITE)}
              </p>
            )}
          </DialogHeader>

          <div className="min-h-0 min-w-0 space-y-4 overflow-y-auto overscroll-contain px-1 py-1">
            {saveConflict && (
              <p role="alert" className="text-destructive text-sm">
                {t.agents.settingsRevisionConflict}
              </p>
            )}
            <div className="space-y-1.5">
              <label
                htmlFor="agent-display-name"
                className="text-sm font-medium"
              >
                {t.agents.settingsDisplayName}
              </label>
              <Input
                id="agent-display-name"
                value={displayName}
                disabled={updateAgent.isPending || !canEdit}
                onChange={(event) => setDisplayName(event.target.value)}
                placeholder={agent.name}
                aria-describedby="agent-display-name-hint"
              />
              <p
                id="agent-display-name-hint"
                className="text-muted-foreground text-xs"
              >
                {t.agents.settingsDisplayNameHint} ({agent.name}){" · "}
                {[...displayName.trim()].length}/100
              </p>
            </div>
            <label className="block space-y-1.5 text-sm font-medium">
              <span>{t.agents.detailsDescription}</span>
              <Textarea
                rows={2}
                value={description}
                disabled={updateAgent.isPending || !canEdit}
                onChange={(event) => setDescription(event.target.value)}
              />
            </label>
            <label className="block space-y-1.5 text-sm font-medium">
              <span>{t.agents.detailsInstructions}</span>
              <Textarea
                rows={5}
                value={soul}
                disabled={updateAgent.isPending || !canEdit}
                onChange={(event) => setSoul(event.target.value)}
              />
            </label>
            {/* Default model */}
            <div className="space-y-1.5">
              <span className="text-sm font-medium">
                {t.agents.settingsModel}
              </span>
              <Select
                value={model}
                disabled={updateAgent.isPending || !canEdit}
                onValueChange={setModel}
              >
                <SelectTrigger
                  className="w-full"
                  aria-label={t.agents.settingsModel}
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={DEFAULT_MODEL_VALUE}>
                    {t.agents.settingsModelDefault}
                  </SelectItem>
                  {models.map((m) => (
                    <SelectItem key={m.name} value={m.name}>
                      {m.display_name || m.name}
                    </SelectItem>
                  ))}
                  {agent.model &&
                    !models.some((item) => item.name === agent.model) && (
                      <SelectItem value={agent.model}>
                        {t.agents.settingsCurrentModel(agent.model)}
                      </SelectItem>
                    )}
                </SelectContent>
              </Select>
              {modelsError ? (
                <div
                  role="alert"
                  className="border-destructive/30 flex flex-col items-start gap-3 rounded-md border p-3 text-sm sm:flex-row sm:items-center sm:justify-between"
                >
                  <span>{t.agents.settingsModelLoadFailed}</span>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={
                      modelsFetching || updateAgent.isPending || !canEdit
                    }
                    onClick={() => void refetchModels()}
                  >
                    {modelsFetching
                      ? t.agents.settingsModelRetrying
                      : t.agents.settingsModelRetry}
                  </Button>
                </div>
              ) : null}
            </div>

            {/* Temperature */}
            <div className="space-y-1.5">
              <span className="text-sm font-medium">
                {t.agents.settingsTemperature}
              </span>
              <Input
                type="number"
                aria-label={t.agents.settingsTemperature}
                min={0}
                max={2}
                step={0.1}
                value={temperature}
                disabled={updateAgent.isPending || !canEdit}
                placeholder={t.agents.settingsInherit}
                onChange={(e) => setTemperature(e.target.value)}
              />
              <p className="text-muted-foreground text-xs">
                {t.agents.settingsTemperatureHint}
              </p>
            </div>

            {/* Max output tokens */}
            <div className="space-y-1.5">
              <span className="text-sm font-medium">
                {t.agents.settingsMaxTokens}
              </span>
              <Input
                type="number"
                aria-label={t.agents.settingsMaxTokens}
                min={1}
                max={MAX_AGENT_OUTPUT_TOKENS}
                step={1}
                value={maxTokens}
                disabled={updateAgent.isPending || !canEdit}
                placeholder={t.agents.settingsMaxTokensPlaceholder}
                onChange={(e) => setMaxTokens(e.target.value)}
              />
            </div>

            {/* Thinking mode (only when the selected model supports it) */}
            {supportsThinking && (
              <div className="space-y-1.5">
                <span className="text-sm font-medium">
                  {t.agents.settingsThinking}
                </span>
                <Select
                  value={thinking}
                  disabled={updateAgent.isPending || !canEdit}
                  onValueChange={(value) =>
                    setThinking(value as typeof thinking)
                  }
                >
                  <SelectTrigger
                    className="w-full"
                    aria-label={t.agents.settingsThinking}
                  >
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value={INHERIT_VALUE}>
                      {t.agents.settingsInherit}
                    </SelectItem>
                    <SelectItem value="on">
                      {t.agents.settingsThinkingOn}
                    </SelectItem>
                    <SelectItem value="off">
                      {t.agents.settingsThinkingOff}
                    </SelectItem>
                  </SelectContent>
                </Select>
              </div>
            )}

            {/* Reasoning effort (only when supported) */}
            {supportsReasoningEffort && (
              <div className="space-y-1.5">
                <span className="text-sm font-medium">
                  {t.agents.settingsReasoningEffort}
                </span>
                <Select
                  value={reasoningEffort}
                  disabled={updateAgent.isPending || !canEdit}
                  onValueChange={setReasoningEffort}
                >
                  <SelectTrigger
                    className="w-full"
                    aria-label={t.agents.settingsReasoningEffort}
                  >
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value={INHERIT_VALUE}>
                      {t.agents.settingsInherit}
                    </SelectItem>
                    {REASONING_EFFORTS.map((effort) => (
                      <SelectItem key={effort} value={effort}>
                        {effort}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            )}

            {canReadSkills && (
              <AgentSkillSelection
                selected={selectedSkills}
                onChange={setSelectedSkills}
                disabled={!canEdit || updateAgent.isPending}
              />
            )}
            {catalog.data ? (
              <div className="space-y-4 border-t pt-4">
                <AgentCapabilitySelection
                  title={t.agents.toolGroupsTitle}
                  description={t.agents.toolGroupsHelp}
                  available={catalog.data.tool_groups}
                  selected={groups}
                  onChange={setGroups}
                  disabled={!canEdit || updateAgent.isPending}
                />
                <AgentCapabilitySelection
                  title={t.agents.mcpServersTitle}
                  description={t.agents.mcpServersHelp}
                  available={catalog.data.mcp_servers}
                  selected={mcpServers}
                  onChange={setMcpServers}
                  disabled={!canEdit || updateAgent.isPending}
                />
              </div>
            ) : catalog.isError ? (
              <div className="flex items-center gap-2" role="status">
                <p className="text-muted-foreground text-xs">
                  {t.agents.capabilityLoadFailed}
                </p>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => void catalog.refetch()}
                  disabled={catalog.isFetching}
                >
                  {t.agents.retry}
                </Button>
              </div>
            ) : null}

            <div className="space-y-2 border-t pt-4">
              <div>
                <p className="text-sm font-medium">
                  {t.settings.subagents.bindingTitle}
                </p>
                <p className="text-muted-foreground text-xs">
                  {t.settings.subagents.bindingDescription}
                </p>
                {!canReadSubagents ? (
                  <p
                    role="status"
                    className="text-muted-foreground mt-2 text-xs"
                  >
                    {t.agents.permissionRequired(PERMISSIONS.SUBAGENTS_READ)}
                  </p>
                ) : null}
              </div>
              <Select
                value={subagentAccess}
                disabled={
                  updateAgent.isPending || !canEdit || !canReadSubagents
                }
                onValueChange={(value) =>
                  setSubagentAccess(value as SubagentAccessSelection)
                }
              >
                <SelectTrigger
                  className="w-full"
                  aria-label={t.settings.subagents.bindingTitle}
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">
                    {t.settings.subagents.allAllowed}
                  </SelectItem>
                  <SelectItem value="none">
                    {t.settings.subagents.noneAllowed}
                  </SelectItem>
                  <SelectItem value="selected">
                    {t.settings.subagents.selectedAllowed}
                  </SelectItem>
                </SelectContent>
              </Select>
              {subagentsError ? (
                <div
                  role="alert"
                  className="border-destructive/30 flex flex-col items-start gap-3 rounded-md border p-3 text-sm sm:flex-row sm:items-center sm:justify-between"
                >
                  <span>
                    {subagents.length === 0
                      ? t.settings.subagents.loadFailed
                      : t.settings.subagents.refreshFailed}
                  </span>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={
                      subagentsFetching || updateAgent.isPending || !canEdit
                    }
                    onClick={() => void refetchSubagents()}
                  >
                    {subagentsFetching
                      ? t.settings.subagents.retrying
                      : t.settings.subagents.retry}
                  </Button>
                </div>
              ) : null}
              {canReadSubagents && subagentAccess === "selected" && (
                <div className="space-y-3 rounded-md border p-3">
                  {!subagentsError &&
                  selectableSubagents.length === 0 &&
                  missingSubagents.length === 0 ? (
                    <p className="text-muted-foreground text-sm">
                      {t.settings.subagents.empty}
                    </p>
                  ) : null}
                  {selectableSubagents.map((item) => (
                    <div key={item.name} className="min-w-0 space-y-1">
                      <label className="flex items-start gap-2 text-sm">
                        <input
                          type="checkbox"
                          className="mt-0.5 size-4 shrink-0"
                          checked={selectedSubagents.includes(item.name)}
                          disabled={updateAgent.isPending || !canEdit}
                          onChange={(event) =>
                            setSelectedSubagents((current) =>
                              event.target.checked
                                ? [...current, item.name]
                                : current.filter((name) => name !== item.name),
                            )
                          }
                        />
                        <span className="min-w-0 font-medium [overflow-wrap:anywhere]">
                          {item.display_name ?? item.name}
                        </span>
                      </label>
                      {item.description && (
                        <details
                          className="group text-muted-foreground ml-6 text-xs"
                          onToggle={(event) => {
                            if (event.currentTarget.open) {
                              event.currentTarget
                                .querySelector("p")
                                ?.scrollIntoView({ block: "nearest" });
                            }
                          }}
                        >
                          <summary
                            className="focus-visible:ring-ring flex cursor-pointer list-none items-start gap-1 rounded-sm focus-visible:ring-2 [&::-webkit-details-marker]:hidden"
                            aria-label={`${item.display_name ?? item.name}: ${t.settings.subagents.descriptionLabel}`}
                            aria-describedby={`${subagentDescriptionId}-${item.name}`}
                          >
                            <ChevronRightIcon className="size-3 shrink-0 transition-transform group-open:rotate-90" />
                            <span
                              id={`${subagentDescriptionId}-${item.name}`}
                              className="line-clamp-2 [overflow-wrap:anywhere] group-open:hidden"
                            >
                              {item.description}
                            </span>
                            <span className="hidden group-open:inline">
                              {t.settings.subagents.descriptionLabel}
                            </span>
                          </summary>
                          <p className="mt-1 [overflow-wrap:anywhere] whitespace-pre-wrap">
                            {item.description}
                          </p>
                        </details>
                      )}
                    </div>
                  ))}
                  {missingSubagents.map((name) => (
                    <label
                      key={name}
                      className="text-muted-foreground flex items-start gap-2 text-sm"
                    >
                      <input
                        type="checkbox"
                        className="mt-0.5 size-4 shrink-0"
                        checked
                        disabled={updateAgent.isPending || !canEdit}
                        onChange={() =>
                          setSelectedSubagents((current) =>
                            current.filter((item) => item !== name),
                          )
                        }
                      />
                      <span className="min-w-0 [overflow-wrap:anywhere]">
                        <span className="font-medium">{name}</span>
                        <span className="block text-xs">
                          {t.settings.subagents.missing}
                        </span>
                      </span>
                    </label>
                  ))}
                </div>
              )}
            </div>
          </div>

          {hasUnsavedChanges && !updateAgent.isPending ? (
            <p role="status" className="text-muted-foreground text-sm">
              {t.agents.settingsUnsaved}
            </p>
          ) : null}

          <DialogFooter>
            <Button
              variant="outline"
              onClick={requestClose}
              disabled={updateAgent.isPending || !canEdit}
            >
              {t.common.cancel}
            </Button>
            <Button
              onClick={handleSave}
              disabled={updateAgent.isPending || !hasUnsavedChanges || !canEdit}
            >
              {updateAgent.isPending ? t.common.loading : t.common.save}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <Dialog
        open={confirmingDiscard}
        onOpenChange={(nextOpen) => {
          if (!nextOpen) setConfirmingDiscard(false);
        }}
      >
        <DialogContent showCloseButton={false}>
          <DialogHeader>
            <DialogTitle>{t.settings.unsavedChangesTitle}</DialogTitle>
            <DialogDescription>
              {t.settings.unsavedChangesDescription}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setConfirmingDiscard(false)}
            >
              {t.settings.keepEditing}
            </Button>
            <Button variant="destructive" onClick={() => onOpenChange(false)}>
              {t.settings.discardChanges}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
