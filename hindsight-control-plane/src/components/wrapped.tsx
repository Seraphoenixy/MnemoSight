"use client";

/**
 * Hindsight Wrapped 2026: a Spotify-style story of the year across every bank,
 * opened from a button in the top bar. The story is the personal recap (it
 * names banks and quotes memories); its last slide offers a share image drawn
 * on a canvas, with counts only: no bank name, no entities, no memory text.
 *
 * The year is summed up per bank by the server (`stats/summary`) and kept in
 * localStorage per account: refreshed once a day while the year is running,
 * kept for good once it is over.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { X } from "lucide-react";
import { client } from "@/lib/api";
import { useBank, type BankInfo } from "@/lib/bank-context";
import { withBasePath } from "@/lib/base-path";
import { resolveHarnessLogo } from "@/lib/harness-logo";
import {
  accountStamp,
  computeWrapped,
  readCache,
  writeCache,
  wrappedInSeason,
  yearRange,
  type BankYear,
  type WrappedStats,
} from "@/lib/wrapped";
import { useFeatures } from "@/lib/features-context";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import {
  Constellation,
  HourDial,
  MemoryMapCanvas,
  Orbit,
  yearStars,
  type Star,
} from "@/components/wrapped-sky";
import { buildMemoryMap, type BankGraph } from "@/lib/memory-map";

const YEAR = 2026;
// One stats-summary call per active bank (the server sums its year up), this many at a time.
const CONCURRENCY = 6;
// The memory constellation reads this many recent memories from each of the top banks.
const MAP_BANKS = 3;
const MAP_MEMORIES_PER_BANK = 120;
const SLIDE_MS = 7000;

// Hindsight palette (globals.css): navy page, brand blue → teal.
const NAVY = "#080C17";
const INK_MUTED = "rgba(220,232,255,0.62)";
const BLUE = "#5BB0FF";
// logo.png is the mark (x 0–185) followed by the wordmark, 139px tall.
const LOGO_SRC = "/logo.png";
const MARK_W = 185;
const MARK_H = 139;

// One faint blue light in the corner; every slide sits on the same ground.
const BACKGROUND = `radial-gradient(1200px 700px at 100% 0%, rgba(0,116,217,0.22), transparent 60%), ${NAVY}`;

async function inPool<T, R>(items: T[], fn: (item: T) => Promise<R>): Promise<R[]> {
  const out: R[] = new Array(items.length);
  let next = 0;
  const worker = async () => {
    while (next < items.length) {
      const i = next++;
      out[i] = await fn(items[i]);
    }
  };
  await Promise.all(Array.from({ length: Math.min(CONCURRENCY, items.length) }, worker));
  return out;
}

async function listAllBanks(): Promise<BankInfo[]> {
  const banks: BankInfo[] = [];
  for (let offset = 0; ; offset += 100) {
    const r = await client.listBanks({ limit: 100, offset });
    banks.push(...r.banks);
    if (r.banks.length < 100 || banks.length >= r.total) return banks;
  }
}

/** The year, and whether every bank answered (a partial year is shown, never cached). */
async function loadWrapped(): Promise<{ stats: WrappedStats; complete: boolean }> {
  const { start, end } = yearRange(YEAR);
  const startDate = start.toISOString();
  // A bank that never had a fact, or was last written before the year, has nothing to add.
  const banks = (await listAllBanks()).filter(
    (b) => b.fact_count > 0 && (!b.last_write_at || b.last_write_at >= startDate)
  );
  // One bank deleted meanwhile, or refused to this caller, must not blank the whole story.
  const years = await inPool(banks, (b) =>
    client
      .getStatsSummary(b.bank_id, startDate, end.toISOString())
      .then((summary): BankYear => ({ name: b.display_alias ?? b.name ?? b.bank_id, summary }))
      .catch(() => null)
  );
  const answered = years.filter((y): y is BankYear => y !== null);
  // Every bank failing is the server failing, not an empty year: show the error, not "nothing this year".
  if (years.length && !answered.length) throw new Error("No bank could be summed up");
  const stats = computeWrapped(YEAR, answered);
  // The constellation is a picture, not a count: without it the story still stands.
  const busiest = [...answered]
    .map((y) => ({
      id: y.summary.bank_id,
      n: y.summary.hours.reduce((a, h) => a + h.world + h.experience + h.observation, 0),
    }))
    .sort((a, b) => b.n - a.n)
    .slice(0, MAP_BANKS);
  // ponytail: the graph has no date filter, so this reads each bank's latest memories; in
  // January most are the new year's and the sky is sparser. A since/until on the graph if it matters.
  const graphs = await Promise.all(
    busiest.map((b) =>
      client
        .getGraph({ bank_id: b.id, limit: MAP_MEMORIES_PER_BANK })
        .then((g) => g as BankGraph)
        .catch(() => null)
    )
  );
  const map = buildMemoryMap(
    graphs.filter((g): g is BankGraph => g !== null),
    start,
    end
  );
  stats.map = map.nodes.length ? map : null;
  return { stats, complete: answered.length === years.length };
}

/** The Hindsight mark alone, cropped out of the full logo. */
function HindsightMark({ size }: { size: number }) {
  return (
    <span
      className="inline-block overflow-hidden shrink-0"
      style={{ width: (size * MARK_W) / MARK_H, height: size }}
    >
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src={withBasePath(LOGO_SRC)} alt="" style={{ height: size, maxWidth: "none" }} />
    </span>
  );
}

// The brand blue → teal, dark enough to read on the light top bar too.
const GRADIENT_TEXT_ON_LIGHT =
  "bg-gradient-to-r from-[#0074D9] to-[#009296] dark:from-[#5BB0FF] dark:to-[#2DD4BF] bg-clip-text text-transparent";

/**
 * The top-bar button that opens the story of the year across every bank,
 * next to the GitHub link. The year is computed in the background as soon as
 * it mounts, so it is usually ready by the time someone presses it; the story
 * shows a loader if it is not.
 */
export function WrappedButton() {
  const t = useTranslations("wrapped");
  const { bankInfos, banksLoading, bankSearch } = useBank();
  const { features } = useFeatures();
  // Off on the server (HINDSIGHT_CP_WRAPPED_ENABLED=false) or past January: no button, nothing read.
  const shown = (features?.wrapped ?? false) && wrappedInSeason(YEAR);
  // The account is read off the unfiltered bank list only: a search in the bank picker narrows
  // `bankInfos`, and must not look like another account (or no account at all).
  // ponytail: the stamp moves once the new list is in, so an account switched in place (without
  // a page load, which nothing in this app does) shows the old year until then; a stamp from the
  // bank context's unfiltered first page if that ever happens.
  const [error, setError] = useState(false);
  const [stamp, setStamp] = useState<string | null>(null);
  const fresh = !banksLoading && !bankSearch ? accountStamp(bankInfos) : stamp;
  if (fresh !== stamp) {
    setStamp(fresh);
    setError(false); // the last account's failure is not this one's
  }
  // `stamp` is null on the server render, so localStorage is only touched in the browser.
  const cached = useMemo(() => (stamp ? readCache(localStorage, YEAR, stamp) : null), [stamp]);
  // Kept with the account it was computed for, so switching account never shows the last one's year.
  const [computed, setComputed] = useState<{ stamp: string | null; stats: WrappedStats } | null>(
    null
  );
  const stats = cached ?? (computed?.stamp === stamp ? computed.stats : null);
  // Bumped when the story is opened after a failed load, so a brief outage is retried.
  const [attempt, setAttempt] = useState(0);
  const [open, setOpen] = useState(false);

  // Computed in the background, then kept: an empty or partial year is not cached, so it fills in later.
  useEffect(() => {
    if (!shown || !stamp || stats) return;
    let cancelled = false;
    loadWrapped()
      .then(({ stats: s, complete }) => {
        if (cancelled) return;
        if (complete && s.memories > 0) writeCache(localStorage, YEAR, stamp, s);
        setComputed({ stamp, stats: s });
      })
      .catch(() => !cancelled && setError(true));
    return () => {
      cancelled = true;
    };
  }, [shown, stamp, stats, attempt]);

  if (!shown || !stamp) return null;
  return (
    <>
      <Button
        variant="outline"
        size="sm"
        onClick={() => {
          if (error) {
            setError(false);
            setAttempt((a) => a + 1);
          }
          setOpen(true);
        }}
        title={t("bannerTitle", { period: YEAR })}
        aria-label={t("bannerTitle", { period: YEAR })}
        className="group h-9 shrink-0 gap-1.5 whitespace-nowrap px-2.5 sm:px-3"
      >
        <span className="transition-transform group-hover:-rotate-6 group-hover:scale-110">
          <HindsightMark size={18} />
        </span>
        <span className={`hidden lg:inline font-semibold ${GRADIENT_TEXT_ON_LIGHT}`}>
          {t("pill", { year: YEAR })}
        </span>
      </Button>
      {open && <WrappedStory stats={stats} error={error} onClose={() => setOpen(false)} />}
    </>
  );
}

/** A slide; `art` is its constellation, drawn beside the words (above them on a phone). */
type Slide = { id: string; render: () => React.ReactNode; art?: () => React.ReactNode };

// Where the top names sit in their constellation (a 100×70 sky), and how they are joined.
const NAME_SPOTS = [
  [22, 18],
  [50, 34],
  [80, 16],
  [70, 56],
  [28, 54],
];
const NAME_LINKS: [number, number][] = [
  [0, 1],
  [1, 2],
  [1, 3],
  [1, 4],
  [3, 4],
];
const BANK_SPOTS = [
  [50, 30],
  [24, 70],
  [78, 72],
];

const short = (s: string, n = 18) => (s.length > n ? `${s.slice(0, n - 1)}…` : s);

function Rise({
  delay = 0,
  children,
  className = "",
}: {
  delay?: number;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <div className={`wrapped-rise ${className}`} style={{ animationDelay: `${delay}ms` }}>
      {children}
    </div>
  );
}

// One type scale for every slide: a blue kicker, one hero (a number or a
// title), a line of body. Left-aligned, flat, white on navy.
const HERO =
  "font-semibold tracking-[-0.04em] leading-[0.9] tabular-nums text-white text-[clamp(3.5rem,15vw,9.5rem)]";
const TITLE = "text-3xl sm:text-5xl font-semibold tracking-tight text-white";
const BODY = "text-lg text-white/60 leading-relaxed max-w-xl";

function Frame({ kicker, children }: { kicker: string; children: React.ReactNode }) {
  return (
    <div className="w-full max-w-2xl text-left">
      <Rise className="mb-6 text-sm font-medium uppercase tracking-[0.18em] text-[#5BB0FF]">
        {kicker}
      </Rise>
      {children}
    </div>
  );
}

function Stat({ value, label }: { value: string; label: string }) {
  return (
    <div className="border-t border-white/10 pt-4">
      <div className="text-4xl font-semibold tracking-tight tabular-nums text-white">{value}</div>
      <div className="mt-1 text-sm text-white/50 first-letter:uppercase">{label}</div>
    </div>
  );
}

function Quote({ text }: { text: string }) {
  return (
    <blockquote className="border-l-2 border-[#5BB0FF] pl-6 text-2xl sm:text-3xl font-medium leading-snug tracking-tight text-white">
      {text}
    </blockquote>
  );
}

function WrappedStory({
  stats,
  error,
  onClose,
}: {
  stats: WrappedStats | null;
  error: boolean;
  onClose: () => void;
}) {
  const t = useTranslations("wrapped");
  const locale = useLocale();
  const [index, setIndex] = useState(0);
  const nf = useMemo(() => new Intl.NumberFormat(locale), [locale]);

  const slides = useMemo<Slide[]>(() => {
    if (!stats) return [];
    if (stats.memories === 0)
      return [
        {
          id: "empty",
          render: () => (
            <Frame kicker={t("brand")}>
              <Rise delay={150} className={TITLE}>
                {t("emptyTitle", { period: YEAR })}
              </Rise>
              <Rise delay={300} className={`${BODY} mt-4`}>
                {t("emptyBody")}
              </Rise>
            </Frame>
          ),
        },
      ];
    const peakMonth = stats.bars.indexOf(Math.max(...stats.bars));
    const year = yearStars(stats.bars);
    const monthLetter = new Intl.DateTimeFormat(locale, { month: "narrow" });
    const busiest = stats.busiestDay
      ? new Intl.DateTimeFormat(locale, { weekday: "long", month: "long", day: "numeric" }).format(
          new Date(`${stats.busiestDay.name}T12:00:00`)
        )
      : null;
    const harness = stats.topHarness ? resolveHarnessLogo(stats.topHarness.name) : null;
    const s: Slide[] = [
      {
        id: "intro",
        render: () => (
          <Frame kicker={t("introKicker")}>
            <Rise delay={150} className={HERO}>
              {YEAR}
            </Rise>
            <Rise delay={300} className={`${BODY} mt-6`}>
              {t("introBody")}
            </Rise>
            <Rise delay={450} className="mt-10 text-sm text-white/40">
              {t("introBanks", { count: stats.banks })}
            </Rise>
          </Frame>
        ),
      },
      {
        id: "memories",
        render: () => (
          <Frame kicker={t("memoriesLead")}>
            <Rise delay={150} className={HERO}>
              {nf.format(stats.memories)}
            </Rise>
            <Rise delay={300} className={`${TITLE} mt-4`}>
              {t("memoriesTitle", { count: stats.memories })}
            </Rise>
            <Rise delay={450} className={`${BODY} mt-6`}>
              {stats.documents === null
                ? t("memoriesBodyNoDocuments", {
                    facts: nf.format(stats.facts),
                    observations: nf.format(stats.observations),
                  })
                : t("memoriesBody", {
                    facts: nf.format(stats.facts),
                    observations: nf.format(stats.observations),
                    documents: nf.format(stats.documents),
                  })}
            </Rise>
          </Frame>
        ),
        art: stats.map ? () => <MemoryMapCanvas map={stats.map!} /> : undefined,
      },
      {
        id: "rhythm",
        render: () => (
          <Frame kicker={t("rhythmTitle")}>
            <div className="mb-10">
              <Constellation
                stars={year}
                links={year.slice(1).map((_, i): [number, number] => [i, i + 1])}
                h={60}
              />
              <div className="relative mt-2 h-4 text-xs text-white/40">
                {year.map((st, i) => (
                  <span
                    key={i}
                    className={`absolute -translate-x-1/2 ${i === peakMonth ? "text-[#5BB0FF]" : ""}`}
                    style={{ left: `${st.x}%` }}
                  >
                    {monthLetter.format(new Date(YEAR, i, 1))}
                  </span>
                ))}
              </div>
            </div>
            <Rise delay={450} className="grid grid-cols-2 gap-8">
              <Stat
                value={nf.format(stats.activeDays)}
                label={t("activeDays", { count: stats.activeDays })}
              />
              <Stat value={nf.format(stats.longestStreak)} label={t("longestStreak")} />
            </Rise>
            {busiest && (
              <Rise delay={600} className={`${BODY} mt-8`}>
                {t("busiestDay", { day: busiest, count: stats.busiestDay!.count })}
              </Rise>
            )}
          </Frame>
        ),
      },
    ];
    if (stats.banks > 1)
      s.push({
        id: "banks",
        render: () => (
          <Frame kicker={t("banksLead")}>
            <Rise delay={150} className={HERO}>
              {nf.format(stats.banks)}
            </Rise>
            <Rise delay={300} className={`${TITLE} mt-4 mb-10`}>
              {t("banksTitle", { count: stats.banks })}
            </Rise>
            <ol className="border-b border-white/10">
              {stats.topBanks.map((b, i) => (
                <Rise key={i} delay={450 + i * 120}>
                  <li className="flex items-baseline gap-6 border-t border-white/10 py-3">
                    <span className="w-6 font-mono text-sm tabular-nums text-white/40">
                      {String(i + 1).padStart(2, "0")}
                    </span>
                    <span className="flex-1 truncate font-mono text-base text-white">{b.name}</span>
                    <span className="text-sm tabular-nums text-white/50">
                      {t("memoriesCount", { count: b.count })}
                    </span>
                  </li>
                </Rise>
              ))}
            </ol>
          </Frame>
        ),
        art: () => {
          const max = stats.topBanks[0]?.count || 1;
          const stars: Star[] = stats.topBanks.map((b, i) => ({
            x: BANK_SPOTS[i][0],
            y: BANK_SPOTS[i][1],
            r: 1.5 + 5 * Math.sqrt(b.count / max),
            tone: i === 0 ? "blue" : i === 1 ? "teal" : "white",
            halo: i === 0,
            label: String(i + 1).padStart(2, "0"),
          }));
          const links: [number, number][] =
            stars.length === 3
              ? [
                  [0, 1],
                  [1, 2],
                  [2, 0],
                ]
              : stars.length === 2
                ? [[0, 1]]
                : [];
          return <Constellation stars={stars} links={links} labelSize={4} />;
        },
      });
    if (stats.topEntities.length)
      s.push({
        id: "names",
        render: () => (
          <Frame kicker={t("namesTitle")}>
            <Constellation
              h={70}
              labelSize={4.2}
              stars={stats.topEntities.map((e, i) => ({
                x: NAME_SPOTS[i][0],
                y: NAME_SPOTS[i][1],
                r: 1.2 + 2.8 * Math.sqrt(e.count / stats.topEntities[0].count),
                tone: i === 0 ? "blue" : "white",
                halo: i === 0,
                label: short(e.name),
                sub: nf.format(e.count),
              }))}
              links={NAME_LINKS.filter(([a, b]) => Math.max(a, b) < stats.topEntities.length)}
            />
          </Frame>
        ),
      });
    if (stats.persona)
      s.push({
        id: "persona",
        render: () => (
          <Frame kicker={t("personaLead")}>
            <Rise delay={150} className={HERO}>
              {String(stats.peakHour).padStart(2, "0")}:00
            </Rise>
            <Rise delay={300} className={`${TITLE} mt-4`}>
              {t(`persona.${stats.persona!}.title`)}
            </Rise>
            <Rise delay={450} className={`${BODY} mt-6`}>
              {t(`persona.${stats.persona!}.body`, {
                hour: String(stats.peakHour).padStart(2, "0"),
              })}
            </Rise>
          </Frame>
        ),
        art: () => <HourDial hourly={stats.hourly} peak={stats.peakHour} />,
      });
    if (stats.topHarness)
      s.push({
        id: "agent",
        render: () => (
          <Frame kicker={t("agentLead")}>
            <Rise delay={300} className={TITLE}>
              {harness?.label ?? stats.topHarness!.name}
            </Rise>
            <Rise delay={450} className={`${BODY} mt-4`}>
              {t("agentBody", { count: stats.topHarness!.count })}
            </Rise>
          </Frame>
        ),
        art: () => <Orbit src={harness ? withBasePath(harness.src) : null} />,
      });
    if (stats.strongestBelief && stats.strongestBelief.proofs > 1)
      s.push({
        id: "belief",
        render: () => (
          <Frame kicker={t("beliefLead")}>
            <Rise delay={150}>
              <Quote text={stats.strongestBelief!.text} />
            </Rise>
            <Rise delay={300} className={`${BODY} mt-6`}>
              {t("beliefBody", { count: stats.strongestBelief!.proofs })}
            </Rise>
          </Frame>
        ),
      });
    if (stats.firstMemory)
      s.push({
        id: "first",
        render: () => (
          <Frame kicker={t("firstLead")}>
            <Rise delay={150}>
              <Quote text={stats.firstMemory!.text} />
            </Rise>
            <Rise delay={300} className={`${BODY} mt-6`}>
              {new Intl.DateTimeFormat(locale, { dateStyle: "long" }).format(
                new Date(stats.firstMemory!.date)
              )}
            </Rise>
          </Frame>
        ),
      });
    return s;
  }, [stats, t, locale, nf]);

  const last = slides.length - 1;
  // Clamped at 0 too: while loading there are no slides, and a tap must not go to -1.
  const next = useCallback(() => setIndex((i) => Math.max(0, Math.min(i + 1, last))), [last]);
  const prev = useCallback(() => setIndex((i) => Math.max(i - 1, 0)), []);

  // Auto-advance like a story; the share slide waits for the viewer.
  useEffect(() => {
    if (!slides.length || index >= last) return;
    const id = setTimeout(next, SLIDE_MS);
    return () => clearTimeout(id);
  }, [index, last, next, slides.length]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
      else if (e.key === "ArrowRight" || e.key === " ") next();
      else if (e.key === "ArrowLeft") prev();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [next, prev, onClose]);

  const slide = slides[index];
  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={t("dialogLabel")}
      style={{ background: BACKGROUND }}
      className="fixed inset-0 z-50 flex flex-col text-white"
    >
      <div className="relative flex gap-1 px-4 pt-4">
        {slides.map((sl, i) => (
          <div key={sl.id} className="h-0.5 flex-1 bg-white/15 overflow-hidden">
            <div
              key={`${sl.id}-${index}`}
              className="h-full bg-white"
              style={
                i === index && index < last
                  ? { animation: `wrapped-progress ${SLIDE_MS}ms linear forwards` }
                  : { width: i <= index ? "100%" : "0%" }
              }
            />
          </div>
        ))}
      </div>
      <div className="relative flex items-center justify-between px-4 py-3">
        <div className="flex items-center gap-2.5">
          <HindsightMark size={22} />
          <span className="font-semibold">Hindsight</span>
          <span className="text-sm text-white/50">{t("pill", { year: YEAR })}</span>
        </div>
        <button
          onClick={onClose}
          aria-label={t("close")}
          className="rounded-md p-2 text-white/70 hover:bg-white/10 hover:text-white"
        >
          <X className="w-5 h-5" />
        </button>
      </div>

      <div className="relative flex-1 min-h-0">
        {!stats && !error && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-4">
            <Spinner size="lg" variant="jump" />
            <div className="text-white/60">{t("loading", { period: YEAR })}</div>
          </div>
        )}
        {error && !stats && (
          <div className="absolute inset-0 flex items-center justify-center text-white/60">
            {t("error")}
          </div>
        )}
        {slide && (
          <>
            {/* Tap zones: left third goes back, the rest forward (not on the share slide). */}
            {index < last && (
              <>
                <button
                  aria-label={t("previous")}
                  onClick={prev}
                  className="absolute inset-y-0 left-0 w-1/3 z-10"
                />
                <button
                  aria-label={t("next")}
                  onClick={next}
                  className="absolute inset-y-0 right-0 w-2/3 z-10"
                />
              </>
            )}
            <div
              key={slide.id}
              className="absolute inset-0 overflow-y-auto flex items-center justify-center px-6 sm:px-12 pb-10"
            >
              {slide.art ? (
                <div className="grid w-full max-w-6xl items-center gap-6 md:grid-cols-2 md:gap-16">
                  <div className="order-2 min-w-0 md:order-1">{slide.render()}</div>
                  <div className="order-1 mx-auto w-full max-w-[34vh] md:order-2 md:max-w-[520px]">
                    {slide.art()}
                  </div>
                </div>
              ) : (
                slide.render()
              )}
            </div>
          </>
        )}
      </div>
    </div>
  );
}

