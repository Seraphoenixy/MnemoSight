import path from "node:path";
import { defineConfig } from "vite";

const dataplane = process.env.HINDSIGHT_CP_DATAPLANE_API_URL || "http://127.0.0.1:8888";

export default defineConfig({
  base: "/ui/",
  esbuild: {
    jsx: "automatic",
  },
  define: {
    "process.env.NEXT_PUBLIC_BASE_PATH": JSON.stringify("/ui"),
    "process.env.NODE_ENV": JSON.stringify(process.env.NODE_ENV || "production"),
    "process.env": JSON.stringify({
      NEXT_PUBLIC_BASE_PATH: "/ui",
      NODE_ENV: process.env.NODE_ENV || "production",
    }),
  },
  resolve: {
    alias: {
      "@/i18n/navigation": path.resolve(__dirname, "src/shims/next-nav.tsx"),
      "@/i18n/routing": path.resolve(__dirname, "src/shims/next-intl.tsx"),
      "next-intl": path.resolve(__dirname, "src/shims/next-intl.tsx"),
      "next/navigation": path.resolve(__dirname, "src/shims/next-nav.tsx"),
      "next/link": path.resolve(__dirname, "src/shims/next-nav.tsx"),
      "next/image": path.resolve(__dirname, "src/shims/next-nav.tsx"),
      "@": path.resolve(__dirname, "src"),
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
  server: {
    host: "127.0.0.1",
    port: Number(process.env.PORT || 9999),
    proxy: {
      "/v1": dataplane,
      "/health": dataplane,
      "/version": dataplane,
    },
  },
});
