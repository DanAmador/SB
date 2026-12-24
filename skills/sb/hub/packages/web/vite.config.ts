import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import babel from "@rolldown/plugin-babel";
import react, { reactCompilerPreset } from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

/** The hub the dev server's /api goes to: the Python hub by default, a fixture server in the Playwright test. */
const hub = process.env.SB_HUB_URL ?? `http://127.0.0.1:${process.env.SB_HUB_PORT ?? "8765"}`;

// Built with relative asset paths: the same files are served at /next/ by the hub and under /v/<token>/ on the phone page.
export default defineConfig(({ command }) => ({
  base: command === "build" ? "./" : "/next/",
  // this folder's own pre-bundled deps, not node_modules/.vite: a work folder's node_modules links the main checkout's,
  // so every folder's dev server shared one cache, and one rewriting it served another's page "504 Outdated Optimize
  // Dep" (2026-12-07: answers.spec's first card never drew while a second checkout's e2e ran)
  cacheDir: path.resolve(import.meta.dirname, ".vite"),
  plugins: [
    react(),
    // the compiler on every component and hook of this package's source, and the build fails on anything it cannot
    // compile. "infer", not "all": "all" memoizes plain helpers too, and those crash when an event handler calls them
    // (useMemoCache outside render). The contract package is plain TypeScript.
    babel({
      include: [/\/packages\/web\/src\//],
      presets: [reactCompilerPreset({ compilationMode: "infer", panicThreshold: "all_errors" })],
    }),
    tailwindcss(),
  ],
  // the contract from this tree, never through node_modules: a work folder's shared node_modules may link another
  // folder's copy, and a page built on an older contract refuses every state the hub has added since
  resolve: {
    alias: {
      "@": path.resolve(import.meta.dirname, "src"),
      "@sb-hub/contract": path.resolve(import.meta.dirname, "../contract/src/index.ts"),
    },
  },
  // one chunk: the in-chat widget inlines the build into a single html file
  build: { chunkSizeWarningLimit: 800, rolldownOptions: { output: { codeSplitting: false } } },
  server: { proxy: { "/api": { target: hub, changeOrigin: true } } },
  // 30 s, not 5: check.py runs these beside a dozen Python test workers, and a file's first render can pass 5 s there
  test: { environment: "jsdom", setupFiles: ["./src/test-setup.ts"], include: ["src/**/*.test.{ts,tsx}"], testTimeout: 30_000 },
}));
