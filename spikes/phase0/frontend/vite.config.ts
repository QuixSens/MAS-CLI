import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Build output and Vite's own cache stay inside this folder.
export default defineConfig({
  plugins: [react()],
  cacheDir: "node_modules/.vite",
  build: { outDir: "dist", emptyOutDir: true },
});
