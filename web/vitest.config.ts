import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";

// O Sonar resolve os caminhos SF: a partir da raiz, mas o npm roda em web/.
const root = fileURLToPath(new URL("../", import.meta.url));

export default defineConfig({
  root,
  cacheDir: "web/node_modules/.vite",
  server: { fs: { allow: [root] } },
  resolve: {
    alias: {
      "@vitest/coverage-v8": fileURLToPath(import.meta.resolve("@vitest/coverage-v8")),
    },
  },
  test: {
    dir: `${root}web`,
    coverage: {
      provider: "v8",
      include: ["kairos_web/ui/js/**"],
      reportsDirectory: "web/.coverage.vitest",
      reporter: [["lcov", { projectRoot: root }], "text-summary"],
    },
  },
});
