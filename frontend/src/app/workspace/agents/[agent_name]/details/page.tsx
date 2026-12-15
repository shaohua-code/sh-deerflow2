"use client";

import { useParams } from "next/navigation";

import { AgentDetails } from "@/components/workspace/agents/agent-details";

export default function AgentDetailsPage() {
  const { agent_name } = useParams<{ agent_name: string }>();
  return <AgentDetails key={agent_name} name={agent_name} />;
}
