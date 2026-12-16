"use client";

import dynamic from "next/dynamic";

import { MessageListSkeleton } from "./skeleton";

// Keep Markdown, math and code rendering outside the empty composer bundle.
export const DeferredMessageList = dynamic(
  () => import("./message-list").then((module) => module.MessageList),
  { loading: MessageListSkeleton },
);
