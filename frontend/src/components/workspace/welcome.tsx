"use client";

import { useSearchParams } from "next/navigation";

import { useI18n } from "@/core/i18n/hooks";
import { cn } from "@/lib/utils";
import { BrandMark } from "@/product/brand-mark";

function WelcomeDescription({ children }: { children: string }) {
  return (
    <p className="text-muted-foreground max-w-lg text-sm leading-6 text-balance sm:text-base sm:leading-7">
      {children}
    </p>
  );
}

export function Welcome({
  className,
  mode,
}: {
  className?: string;
  mode?: "ultra" | "pro" | "thinking" | "flash";
}) {
  const { t } = useI18n();
  const searchParams = useSearchParams();
  const isSkillMode = searchParams.get("mode") === "skill";

  return (
    <div
      className={cn(
        "mx-auto flex w-full max-w-3xl flex-col items-center justify-center gap-3 px-3 pb-3 text-center sm:gap-4 sm:px-8 sm:pb-5",
        className,
      )}
    >
      <div className="text-primary inline-flex items-center gap-2.5 text-sm font-semibold">
        <BrandMark className="size-8 rounded-[10px]" />
        {isSkillMode
          ? t.welcome.createYourOwnSkill
          : mode === "ultra"
            ? "Ultra"
            : t.welcome.workspaceLabel}
      </div>
      <h1 className="max-w-3xl text-[1.65rem] leading-tight font-semibold tracking-tight text-balance sm:text-4xl lg:text-[2.5rem]">
        {isSkillMode ? t.welcome.createYourOwnSkill : t.welcome.greeting}
      </h1>
      <WelcomeDescription>
        {isSkillMode
          ? t.welcome.createYourOwnSkillDescription
          : t.welcome.description}
      </WelcomeDescription>
    </div>
  );
}
