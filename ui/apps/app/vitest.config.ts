import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import { resolve } from "node:path";

export default defineConfig({
  plugins: [react()],
  css: { postcss: { plugins: [] } },
  resolve: {
    alias: {
      "@": resolve(__dirname, "./src"),
    },
  },
  test: {
    environment: "jsdom",
    env: { NEXT_PUBLIC_KIWI_URL: "http://kb.example.test:3333" },
    server: { deps: { inline: [/@copilotkit\/react-core/] } },
  },
});
