"use client";

import React, { createContext, useContext, useEffect, useState } from "react";
import { defaultLocale, locales, type Locale } from "@/i18n/config";
import enMessages from "@/messages/en.json";

type Messages = Record<string, any>;

const messageLoaders: Record<Locale, () => Promise<{ default: Messages }>> = {
  en: () => Promise.resolve({ default: enMessages as Messages }),
  es: () => import("@/messages/es.json"),
  fr: () => import("@/messages/fr.json"),
  de: () => import("@/messages/de.json"),
  pt: () => import("@/messages/pt.json"),
  ja: () => import("@/messages/ja.json"),
  ko: () => import("@/messages/ko.json"),
  "zh-CN": () => import("@/messages/zh-CN.json"),
  "zh-TW": () => import("@/messages/zh-TW.json"),
  "yue-Hant": () => import("@/messages/yue-Hant.json"),
};

interface IntlContextValue {
  locale: Locale;
  messages: Messages;
  setLocale: (next: Locale) => void;
}

const IntlContext = createContext<IntlContextValue>({
  locale: defaultLocale,
  messages: enMessages as Messages,
  setLocale: () => {},
});

function detectInitialLocale(): Locale {
  if (typeof window === "undefined") return defaultLocale;
  const saved = window.localStorage.getItem("hindsight_locale");
  if (saved && (locales as readonly string[]).includes(saved)) {
    return saved as Locale;
  }
  const cookieMatch = document.cookie.match(/(?:^|;\s*)NEXT_LOCALE=([^;]+)/);
  if (cookieMatch) {
    const val = decodeURIComponent(cookieMatch[1]);
    if ((locales as readonly string[]).includes(val)) return val as Locale;
  }
  const nav = navigator.language;
  if ((locales as readonly string[]).includes(nav)) return nav as Locale;
  if (nav.startsWith("zh")) return "zh-CN";
  const base = nav.split("-")[0];
  if ((locales as readonly string[]).includes(base)) return base as Locale;
  return defaultLocale;
}

export function NextIntlClientProvider({ children }: { children: React.ReactNode }) {
  const [locale, setLocaleState] = useState<Locale>(detectInitialLocale);
  const [messages, setMessages] = useState<Messages>(enMessages as Messages);

  useEffect(() => {
    let cancelled = false;
    const loader = messageLoaders[locale] ?? messageLoaders.en;
    void loader().then((mod) => {
      if (!cancelled) setMessages(mod.default);
    });
    return () => {
      cancelled = true;
    };
  }, [locale]);

  const setLocale = (next: Locale) => {
    if (typeof window !== "undefined") {
      window.localStorage.setItem("hindsight_locale", next);
      document.cookie = `NEXT_LOCALE=${encodeURIComponent(next)}; path=/; max-age=31536000`;
    }
    setLocaleState(next);
  };

  return (
    <IntlContext.Provider value={{ locale, messages, setLocale }}>{children}</IntlContext.Provider>
  );
}

function getNested(obj: Messages, key: string): unknown {
  const parts = key.split(".");
  let cur: unknown = obj;
  for (const part of parts) {
    if (cur && typeof cur === "object" && part in (cur as Record<string, unknown>)) {
      cur = (cur as Record<string, unknown>)[part];
    } else {
      return undefined;
    }
  }
  return cur;
}

function formatMessage(template: string, values?: Record<string, unknown>): string {
  if (!values) return template;
  return template.replace(/\{(\w+)(?:,\s*plural,([^}]+))?\}/g, (_m, name, pluralSpec) => {
    const val = values[name];
    if (pluralSpec && typeof val === "number") {
      const otherMatch = /other\s*\{([^}]*)\}/.exec(pluralSpec);
      const oneMatch = /one\s*\{([^}]*)\}/.exec(pluralSpec);
      const picked = val === 1 && oneMatch ? oneMatch[1] : otherMatch ? otherMatch[1] : String(val);
      return picked.replace(/#/g, String(val));
    }
    return val === undefined || val === null ? "" : String(val);
  });
}

export function useTranslations(namespace?: string) {
  const { messages } = useContext(IntlContext);
  const base = namespace ? (getNested(messages, namespace) as Messages | undefined) : messages;
  const fallbackBase = namespace
    ? (getNested(enMessages as Messages, namespace) as Messages | undefined)
    : (enMessages as Messages);

  const t = ((key: string, values?: Record<string, unknown>) => {
    const raw = (base && getNested(base, key)) ?? (fallbackBase && getNested(fallbackBase, key));
    if (typeof raw === "string") return formatMessage(raw, values);
    return key;
  }) as ((key: string, values?: Record<string, unknown>) => string) & {
    raw: (key: string) => unknown;
    has: (key: string) => boolean;
    rich: (key: string, values?: Record<string, unknown>) => React.ReactNode;
    markup: (key: string, values?: Record<string, unknown>) => string;
  };

  t.raw = (key: string) =>
    (base && getNested(base, key)) ?? (fallbackBase && getNested(fallbackBase, key));
  t.has = (key: string) =>
    ((base && getNested(base, key)) ?? (fallbackBase && getNested(fallbackBase, key))) !==
    undefined;
  t.markup = (key: string, values?: Record<string, unknown>) => t(key, values);
  t.rich = (key: string, values?: Record<string, unknown>): React.ReactNode => {
    const text = t(key, values);
    if (!values) return text;
    const parts: React.ReactNode[] = [];
    const tagRegex = /<(\w+)>(.*?)<\/\1>/g;
    let lastIndex = 0;
    let match: RegExpExecArray | null;
    let idx = 0;
    while ((match = tagRegex.exec(text)) !== null) {
      if (match.index > lastIndex) {
        parts.push(text.slice(lastIndex, match.index));
      }
      const tagName = match[1];
      const inner = match[2];
      const renderer = values[tagName];
      if (typeof renderer === "function") {
        parts.push(
          <React.Fragment key={idx++}>
            {(renderer as (c: React.ReactNode) => React.ReactNode)(inner)}
          </React.Fragment>
        );
      } else {
        parts.push(inner);
      }
      lastIndex = match.index + match[0].length;
    }
    if (lastIndex < text.length) {
      parts.push(text.slice(lastIndex));
    }
    return parts.length <= 1 ? (parts[0] ?? text) : parts;
  };
  return t;
}

export function useLocale(): Locale {
  return useContext(IntlContext).locale;
}

export function useSetLocale() {
  return useContext(IntlContext).setLocale;
}

export function hasLocale(list: readonly string[], candidate: unknown): candidate is Locale {
  return typeof candidate === "string" && list.includes(candidate);
}

export function defineRouting<T>(config: T): T {
  return config;
}

export function useNow(options?: { updateInterval?: number }): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const ms = options?.updateInterval ?? 60_000;
    const id = window.setInterval(() => setNow(new Date()), ms);
    return () => window.clearInterval(id);
  }, [options?.updateInterval]);
  return now;
}
