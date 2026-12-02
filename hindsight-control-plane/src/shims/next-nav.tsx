"use client";

import React, { useCallback, useMemo, useSyncExternalStore } from "react";
import { stripBasePath, withBasePath } from "@/lib/base-path";

const listeners = new Set<() => void>();

function notifyRouteChange() {
  for (const fn of listeners) fn();
}

if (typeof window !== "undefined") {
  window.addEventListener("popstate", notifyRouteChange);
  const origPushState = window.history.pushState.bind(window.history);
  const origReplaceState = window.history.replaceState.bind(window.history);
  window.history.pushState = (...args) => {
    origPushState(...args);
    notifyRouteChange();
  };
  window.history.replaceState = (...args) => {
    origReplaceState(...args);
    notifyRouteChange();
  };
}

function subscribe(cb: () => void) {
  listeners.add(cb);
  return () => listeners.delete(cb);
}

function getLocationSnapshot() {
  if (typeof window === "undefined") return "/";
  return `${window.location.pathname}${window.location.search}`;
}

export function navigateTo(href: string, replace = false) {
  if (typeof window === "undefined") return;
  const target = href.startsWith("http")
    ? href
    : withBasePath(href.startsWith("/") ? href : `/${href}`);
  if (target.startsWith("http")) {
    window.location.assign(target);
    return;
  }
  if (replace) {
    window.history.replaceState({}, "", target);
  } else {
    window.history.pushState({}, "", target);
  }
  notifyRouteChange();
}

export function usePathname(): string {
  const full = useSyncExternalStore(subscribe, getLocationSnapshot, () => "/");
  const idx = full.indexOf("?");
  const rawPath = idx >= 0 ? full.slice(0, idx) : full;
  return stripBasePath(rawPath) || "/";
}

export function useSearchParams(): URLSearchParams {
  const full = useSyncExternalStore(subscribe, getLocationSnapshot, () => "/");
  const idx = full.indexOf("?");
  const query = idx >= 0 ? full.slice(idx + 1) : "";
  return useMemo(() => new URLSearchParams(query), [query]);
}

export function useParams<T extends Record<string, string> = Record<string, string>>(): T {
  const pathname = usePathname();
  return useMemo(() => {
    const parts = pathname.split("/").filter(Boolean);
    if (parts[0] === "banks" && parts[1]) {
      return { bankId: decodeURIComponent(parts[1]) } as unknown as T;
    }
    if (parts[0] === "knowledge-banks" && parts[1]) {
      return { bankId: decodeURIComponent(parts[1]) } as unknown as T;
    }
    return {} as T;
  }, [pathname]);
}

export function useRouter() {
  const push = useCallback((href: string) => navigateTo(href, false), []);
  const replace = useCallback((href: string) => navigateTo(href, true), []);
  const back = useCallback(() => window.history.back(), []);
  const refresh = useCallback(() => notifyRouteChange(), []);
  return useMemo(() => ({ push, replace, back, refresh }), [push, replace, back, refresh]);
}

export function redirect(href: string): never {
  navigateTo(href, true);
  throw new Error(`Redirecting to ${href}`);
}

export interface LinkProps extends Omit<React.AnchorHTMLAttributes<HTMLAnchorElement>, "href"> {
  href: string | { pathname?: string; query?: Record<string, string> };
  prefetch?: boolean;
  replace?: boolean;
}

export function Link({ href, onClick, replace, children, ...rest }: LinkProps) {
  const resolved =
    typeof href === "string"
      ? href
      : `${href?.pathname || "/"}${href?.query ? `?${new URLSearchParams(href.query).toString()}` : ""}`;
  const isExternal = /^https?:\/\//i.test(resolved);
  const fullHref = isExternal ? resolved : withBasePath(resolved);

  return (
    <a
      href={fullHref}
      onClick={(e) => {
        onClick?.(e);
        if (
          !e.defaultPrevented &&
          !isExternal &&
          e.button === 0 &&
          !e.metaKey &&
          !e.ctrlKey &&
          !e.shiftKey &&
          !e.altKey
        ) {
          e.preventDefault();
          navigateTo(resolved, replace);
        }
      }}
      {...rest}
    >
      {children}
    </a>
  );
}

export default Link;

export function Image(
  props: React.ImgHTMLAttributes<HTMLImageElement> & { unoptimized?: boolean }
) {
  const { unoptimized: _u, src, ...rest } = props;
  const resolvedSrc = typeof src === "string" && src.startsWith("/") ? withBasePath(src) : src;
  return <img src={resolvedSrc} {...rest} />;
}
