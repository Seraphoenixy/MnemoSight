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
      "next-intl": path.resolve(__dirname, "src/shims/next-intl.tsx"),
      "next/navigation": path.resolve(__dirname, "src/shims/next-nav.tsx"),
      "next/link": path.resolve(__dirname, "src/shims/next-nav.tsx"),
      "@": path.resolve(__dirname, "src"),
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    rolldownOptions: {
      output: { strictExecutionOrder: true },
      onLog(level, log, handler) {
        if (log.code === "MODULE_LEVEL_DIRECTIVE" && log.message.includes('"use client"')) return;
        handler(level, log);
      },
    },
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
