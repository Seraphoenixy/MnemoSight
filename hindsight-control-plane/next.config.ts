import type { NextConfig } from "next";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import path from "path";
import createNextIntlPlugin from "next-intl/plugin";
import { maxUploadBytes } from "./src/lib/upload-limit";

const withNextIntl = createNextIntlPlugin("./src/i18n/request.ts");

const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';

// Use a port-scoped distDir so multiple dev instances don't collide on the lock file
const distDir = process.env.PORT && process.env.PORT !== '9999'
  ? `.next-${process.env.PORT}`
  : '.next';

// Next appends exact distDir type globs to its tsconfig even when a wildcard
// already matches them. Give port-scoped builds an ignored config to update.
const scopedTsconfig = distDir === ".next" ? undefined : `${distDir}.tsconfig.json`;
if (scopedTsconfig) {
  const configPath = path.join(__dirname, scopedTsconfig);
  if (!existsSync(configPath)) {
    const baseConfig = JSON.parse(readFileSync(path.join(__dirname, "tsconfig.json"), "utf8"));
    writeFileSync(configPath, JSON.stringify({ extends: "./tsconfig.json", include: baseConfig.include }));
  }
}

// Maximum request body size (see src/lib/upload-limit.ts): Next.js truncates a longer body
// that passes through middleware (default 10MB), so the middleware refuses one with a 413.
const maxUploadBodySize = maxUploadBytes();

const nextConfig: NextConfig = {
  output: 'standalone',
  distDir,
  typescript: scopedTsconfig ? { tsconfigPath: scopedTsconfig } : undefined,
  basePath: basePath,
  assetPrefix: basePath,
  // Disable request logging in production
  logging: false,
  experimental: {
    proxyClientMaxBodySize: maxUploadBodySize,
  },
  // Set the monorepo root explicitly to avoid detecting wrong lockfiles in parent directories
  turbopack: {
    root: path.resolve(__dirname, '..'),
  },
};

export default withNextIntl(nextConfig);
