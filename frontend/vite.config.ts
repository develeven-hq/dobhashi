import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const OUT_DIR = path.resolve(__dirname, "../web_dist");
const OVERLAY_DIR = path.resolve(__dirname, "wiki-overlay");
const OVERLAY_FILES = ["wiki-overlay.js", "wiki-overlay.css"];

function copyWikiOverlayPlugin(): Plugin {
  return {
    name: "copy-wiki-overlay",
    apply: "build",
    closeBundle() {
      fs.mkdirSync(OUT_DIR, { recursive: true });
      for (const file of OVERLAY_FILES) {
        const src = path.join(OVERLAY_DIR, file);
        const dest = path.join(OUT_DIR, file);
        if (!fs.existsSync(src)) {
          throw new Error(`Missing wiki-overlay asset: ${src}`);
        }
        fs.copyFileSync(src, dest);
      }
    },
  };
}

export default defineConfig({
  plugins: [react(), copyWikiOverlayPlugin()],
  build: {
    outDir: OUT_DIR,
    emptyOutDir: true,
    sourcemap: false,
  },
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
      "/wiki": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
});
