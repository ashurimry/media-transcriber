import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    // In dev the UI talks to a locally running API; in Docker, nginx does this proxying.
    proxy: { "/api": "http://localhost:8000" },
  },
});
