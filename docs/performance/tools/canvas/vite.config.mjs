import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";
import { fileURLToPath } from "node:url";
import path from "node:path";

const root = path.dirname(fileURLToPath(import.meta.url));
const targetSrc = process.env.QIO_TARGET_SRC;
if (!targetSrc) throw new Error("QIO_TARGET_SRC is required");

export default defineConfig({
  root,
  cacheDir: path.join(root, ".vite-cache"),
  logLevel: "warn",
  plugins: [vue()],
  resolve: {
    alias: [{ find: /^@target(?=\/)/, replacement: targetSrc }],
  },
  build: {
    outDir: process.env.QIO_OUT_DIR || path.join(root, "dist"),
    emptyOutDir: true,
    minify: process.env.QIO_NO_MINIFY ? false : "esbuild",
    sourcemap: false,
    target: "es2020",
    chunkSizeWarningLimit: 100000,
  },
});
