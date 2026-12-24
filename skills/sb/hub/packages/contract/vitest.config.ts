import { defineConfig } from "vitest/config";
// 30 s, not 5: check.py runs these beside a dozen Python test workers, and the tests that run sbmap.py can pass 5 s there
export default defineConfig({ test: { testTimeout: 30_000 } });
