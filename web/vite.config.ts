import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The build is served by the API itself. The dev server proxies to it, keeping one origin.
export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    proxy: { "/api": { target: "http://127.0.0.1:8000", changeOrigin: true } },
  },
});
