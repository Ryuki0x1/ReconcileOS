import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

const THIRD_PARTY_NOTICES_PATH = fileURLToPath(
  new URL("./src/components/ui/THIRD_PARTY_NOTICES.md", import.meta.url),
);

function thirdPartyNoticesPlugin(): Plugin {
  return {
    name: "reconcileos-third-party-notices",
    generateBundle() {
      this.emitFile({
        type: "asset",
        fileName: "THIRD_PARTY_NOTICES.md",
        source: readFileSync(THIRD_PARTY_NOTICES_PATH),
      });
    },
  };
}

export default defineConfig({
  plugins: [react(), tailwindcss(), thirdPartyNoticesPlugin()],
  server: {
    port: 5173,
  },
});
