"use client";

import { FolderKanban, ShieldCheck, Workflow } from "lucide-react";
import type { ReactNode } from "react";

import { LocaleSwitcher } from "@/components/locale-switcher";
import { useI18n } from "@/core/i18n/hooks";
import { BrandMark } from "@/product/brand-mark";
import { usePublicProductBrandName } from "@/product/public-brand";

const featureIcons = [ShieldCheck, Workflow, FolderKanban] as const;

/**
 * 登录和管理员初始化共用的产品外壳。
 * 中文说明：品牌介绍只放在桌面侧栏，窄屏隐藏以给认证表单留空间；children 保持
 * 原有 Gateway 认证流程不变，后续页面品牌化也只需调整这个自有组件。
 */
export function AuthShell({ children }: { children: ReactNode }) {
  const { t, locale, changeLocale } = useI18n();
  const brandName = usePublicProductBrandName(locale);

  return (
    <main className="bg-background relative flex min-h-svh items-center justify-center px-4 pt-16 pb-6 sm:px-6 lg:py-14">
      <div className="absolute top-4 right-4 z-20">
        <LocaleSwitcher locale={locale} onLocaleChange={changeLocale} />
      </div>

      <div className="border-border/70 bg-card relative my-auto grid w-full max-w-[1120px] overflow-hidden rounded-2xl border shadow-[0_18px_56px_-24px_rgb(14_30_72/0.22)] lg:min-h-[min(680px,calc(100svh-7rem))] lg:grid-cols-[1.04fr_0.96fr]">
        <aside className="relative isolate hidden overflow-hidden bg-[#152655] p-10 text-white lg:flex lg:flex-col lg:justify-between xl:p-14">
          <div
            aria-hidden="true"
            className="flow-lines pointer-events-none absolute -right-20 -bottom-4 -z-10 h-64 w-full opacity-40"
          />
          <div className="relative flex items-center gap-3">
            <BrandMark className="size-11 rounded-2xl" />
            <span
              className="max-w-[18rem] truncate text-lg font-semibold tracking-tight"
              title={brandName}
            >
              {brandName}
            </span>
          </div>

          <div className="relative my-10 max-w-lg">
            <div className="mb-4 flex items-center gap-2 text-sm font-medium text-emerald-200">
              <span className="size-1.5 rounded-full bg-emerald-300 shadow-[0_0_12px_rgba(110,231,183,0.8)]" />
              {t.login.heroKicker}
            </div>
            <h2 className="text-4xl leading-[1.18] font-semibold tracking-tight whitespace-pre-line xl:text-5xl">
              {t.login.heroTitle}
            </h2>
            <p className="mt-5 max-w-md text-sm leading-7 text-blue-100 xl:text-base">
              {t.login.heroDescription}
            </p>

            <ul className="mt-8 space-y-4">
              {t.login.heroFeatures.map((feature, index) => {
                const Icon = featureIcons[index] ?? ShieldCheck;
                return (
                  <li key={feature} className="flex items-center gap-3 text-sm">
                    <span className="grid size-9 shrink-0 place-items-center rounded-xl border border-white/10 bg-white/[0.07] text-blue-100">
                      <Icon aria-hidden="true" className="size-4" />
                    </span>
                    <span className="text-white/85">{feature}</span>
                  </li>
                );
              })}
            </ul>
          </div>

          <p className="relative text-xs leading-5 text-blue-100">
            {t.login.heroFooter}
          </p>
        </aside>

        <section
          aria-label={brandName}
          className="relative flex items-center justify-center px-6 py-10 sm:px-10 sm:py-12 md:px-14"
        >
          <div className="w-full max-w-md">{children}</div>
        </section>
      </div>
    </main>
  );
}
