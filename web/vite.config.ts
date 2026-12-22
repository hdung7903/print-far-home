import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const target = process.env.PFH_HUB ?? "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/api": { target, changeOrigin: true, ws: true },
      "/agent": { target, changeOrigin: true },
      "^/s/": { target, changeOrigin: true },
      "^/i/": { target, changeOrigin: true },
    },
  },
  build: { outDir: "dist", sourcemap: false },
});
