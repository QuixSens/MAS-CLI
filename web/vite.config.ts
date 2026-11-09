import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Output and Vite's cache stay inside web/. No inline scripts or styles are
// emitted, so the server's CSP (script-src 'self'; style-src 'self') holds.
export default defineConfig({
  plugins: [react()],
  cacheDir: "node_modules/.vite",
  build: {
    outDir: "dist",
    emptyOutDir: true,
    assetsInlineLimit: 0,
    cssCodeSplit: false,
    sourcemap: false,
  },
});
