import {
  Check,
  ArrowUpRight,
  FileText,
  Layers3,
  Search,
  ShieldCheck,
} from "lucide-react";
import Link from "next/link";

import { LocaleSwitcher } from "@/components/locale-switcher";

import { productBrand } from "./brand";
import { BrandMark } from "./brand-mark";
import { getProductCopy } from "./copy";
import { PublicProductBrandName } from "./public-brand";

/**
 * 自有公开首页的页面组合层，app/page.tsx 负责将根路由接入这里。
 * 品牌名可从匿名白名单 API 更新，其他内容使用本地双语文案；登录与工作台链接仍沿用现有路由。
 */
export function ProductLandingPage({ locale }: { locale: "en-US" | "zh-CN" }) {
  const copy = getProductCopy(locale);

  return (
    <main className="relative isolate min-h-screen overflow-hidden bg-[#0c152b] text-[#f4f7ff]">
      <div
        aria-hidden="true"
        className="flow-lines pointer-events-none absolute top-52 right-0 -z-10 h-[32rem] w-full opacity-30 sm:top-64 lg:top-12 lg:w-2/3 lg:opacity-50"
      />
      <header className="relative z-10 mx-auto flex w-full max-w-7xl items-center justify-between gap-2 px-5 py-5 sm:gap-3 sm:px-8 lg:px-12">
        <Link href="/" className="flex min-w-0 items-center gap-3">
          <BrandMark />
          <PublicProductBrandName
            locale={locale}
            className="max-w-[12rem] truncate text-[15px] font-semibold tracking-tight"
          />
        </Link>
        <div className="flex shrink-0 items-center gap-1.5 sm:gap-3">
          <LocaleSwitcher
            locale={locale}
            className="h-8 gap-1 px-2 sm:h-9 sm:gap-2 sm:px-3"
          />
          <Link
            href="/login"
            className="hidden rounded-xl px-4 py-2.5 text-sm font-medium text-blue-100 transition-colors hover:bg-white/10 hover:text-white sm:inline-flex"
          >
            {copy.signIn}
          </Link>
          <Link
            href="/workspace"
            // 移动端首屏已经有主入口；隐藏重复的顶部按钮，为品牌名和语言切换留出宽度。
            className="hidden items-center gap-2 rounded-lg border border-white/25 px-4 py-2.5 text-sm font-semibold shadow-sm transition hover:opacity-90 sm:inline-flex"
          >
            <span className="max-[359px]:sr-only min-[360px]:not-sr-only">
              {copy.enterWorkspace}
            </span>
            <ArrowUpRight className="size-4" />
          </Link>
        </div>
      </header>

      <section className="mx-auto grid w-full max-w-7xl items-center gap-12 px-5 py-12 sm:px-8 sm:py-16 lg:grid-cols-[1.08fr_1fr] lg:gap-20 lg:px-12 lg:py-24">
        <div>
          <h1 className="max-w-[10em] text-4xl leading-[1.15] font-semibold tracking-tight text-balance sm:text-5xl lg:text-[clamp(3.25rem,5vw,4.5rem)]">
            {copy.landingTitle}
          </h1>
          <p className="mt-6 max-w-md text-base leading-7 text-pretty text-[#c0cce6] sm:text-lg sm:leading-8">
            {copy.landingDescription}
          </p>
          <div className="mt-8 flex flex-wrap items-center gap-x-6 gap-y-4">
            <Link
              href="/workspace"
              className="inline-flex h-12 items-center gap-4 rounded-lg bg-[#88eed3] px-5 text-sm font-semibold text-[#0c2341] transition-colors hover:bg-[#b1f6e5]"
            >
              {copy.enterWorkspace}
              <ArrowUpRight className="size-4" />
            </Link>
            <span className="inline-flex items-center gap-2 text-xs text-[#bbc9e5]">
              <ShieldCheck className="size-4" />
              {copy.landingOwnershipNote}
            </span>
          </div>
        </div>

        <figure className="mx-auto w-full max-w-lg">
          <figcaption className="mb-4 flex items-center justify-between gap-3 text-sm font-medium text-blue-100">
            <span className="inline-flex items-center gap-2">
              <BrandMark className="size-7 rounded-lg" />
              {copy.previewWorkspace}
            </span>
            <span className="text-xs">{copy.previewBadge}</span>
          </figcaption>
          <div className="relative ml-3 rounded-2xl rounded-tr-sm border border-[#7c90fa] bg-[#3549ac] px-5 py-4 text-sm leading-6 text-white sm:ml-14 sm:text-base">
            {copy.previewQuestion}
          </div>
          <div className="relative mt-5 mr-3 rounded-2xl rounded-tl-sm bg-[#f5f8ff] p-5 text-[#142654] shadow-2xl sm:mr-14 sm:p-7">
            <div className="flex items-center gap-3">
              <FileText className="size-5 text-indigo-600" />
              <h2 className="text-lg font-semibold tracking-tight sm:text-xl">
                {copy.previewQuestionTitle}
              </h2>
            </div>
            <svg
              aria-hidden="true"
              viewBox="0 0 360 100"
              fill="none"
              className="my-4 w-full"
            >
              <path
                d="M0 15H360M0 50H360M0 85H360"
                stroke="#d2dbed"
                strokeDasharray="4 4"
              />
              <path
                d="M0 82 45 62 90 76 135 38 180 46 225 19 270 42 315 24 356 10V100H0Z"
                fill="#e5eaff"
              />
              <path
                d="M0 82 45 62 90 76 135 38 180 46 225 19 270 42 315 24 356 10"
                stroke="#5261dc"
                strokeWidth="3"
                strokeLinejoin="round"
              />
              <path
                d="M0 95 45 87 90 90 135 70 180 74 225 51 270 66 315 62 356 39"
                stroke="#18a489"
                strokeWidth="2.5"
                strokeLinejoin="round"
              />
              <circle cx="355" cy="10" r="4" fill="#5261dc" />
              <circle cx="355" cy="39" r="4" fill="#18a489" />
            </svg>
            <div className="flex items-start gap-2 text-sm leading-6 text-[#425477]">
              <Check className="mt-1 size-4 shrink-0 text-emerald-700" />
              {copy.previewFooter}
            </div>
          </div>
        </figure>
      </section>

      <section
        aria-label={copy.capabilities}
        className="mx-auto grid max-w-7xl gap-7 border-y border-white/10 px-5 py-9 sm:px-8 md:grid-cols-3 lg:gap-16 lg:px-12 lg:py-12"
      >
        {(
          [
            [Search, copy.research, copy.researchDescription],
            [FileText, copy.create, copy.createDescription],
            [Layers3, copy.organize, copy.organizeDescription],
          ] as const
        ).map(([Icon, title, description]) => (
          <article key={title} className="flex gap-4">
            <Icon
              aria-hidden="true"
              className="mt-0.5 size-5 shrink-0 text-[#88eed3]"
            />
            <div>
              <h2 className="text-base font-semibold">{title}</h2>
              <p className="mt-2 text-sm leading-6 text-[#b9c7e3]">
                {description}
              </p>
            </div>
          </article>
        ))}
      </section>

      <footer className="mx-auto flex max-w-7xl flex-wrap justify-between gap-3 px-5 py-7 text-xs text-[#a6b7dc] sm:px-8 lg:px-12">
        <PublicProductBrandName
          locale={locale}
          className="max-w-full truncate font-medium"
        />
        <a
          href={productBrand.sourceUrl}
          target="_blank"
          rel="noopener noreferrer"
          className="hover:text-white"
        >
          {copy.poweredBy}
        </a>
      </footer>
    </main>
  );
}
