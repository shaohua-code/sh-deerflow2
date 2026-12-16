import { useQuery } from "@tanstack/react-query";

import {
  fetchFeatures,
  type FeaturesResponse,
  selectConversationReferences,
  selectSubagentBatches,
} from "./api";

// 同一工作台内共享 Gateway 响应。短暂复用成功结果，覆盖分批挂载的聊天控件。
// 智能体入口仍在每次挂载时检查配置，失败则沿用原有的浏览器回退策略。
export function useGatewayFeature<T>(
  select: (features: FeaturesResponse) => T,
  staleTime = 5_000,
) {
  return useQuery({
    queryKey: ["features"],
    queryFn: fetchFeatures,
    select,
    staleTime,
    refetchOnMount: true,
    retry: false,
  });
}

export function useBrowserControlEnabled() {
  const { data, isPending } = useGatewayFeature(
    (features) => features.browser_control?.enabled ?? false,
  );

  return {
    enabled: data ?? false,
    isLoading: isPending,
  };
}

export function useMcpTasksEnabled() {
  const { data, isPending } = useGatewayFeature(
    (features) => features.mcp_tasks?.enabled ?? false,
  );

  return {
    enabled: data ?? false,
    isLoading: isPending,
  };
}

export function useSubagentBatchesCapability() {
  const { data, isPending } = useGatewayFeature(selectSubagentBatches);
  return {
    repositoryAvailable: data?.repositoryAvailable ?? false,
    workerRunning: data?.workerRunning ?? false,
    maxRunning: data?.maxRunning ?? 0,
    isLoading: isPending,
  };
}

export function useConversationReferencesCapability() {
  const { data, isPending } = useGatewayFeature(selectConversationReferences);
  return {
    enabled: data?.enabled ?? false,
    maxReferences: data?.maxReferences ?? 0,
    isLoading: isPending,
  };
}
