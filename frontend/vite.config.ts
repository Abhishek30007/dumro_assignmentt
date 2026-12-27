import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// /api/* goes to the backend with the prefix removed. nginx does the same in Docker.
const api = {
  "/api": { target: "http://127.0.0.1:8000", ws: true, rewrite: (p: string) => p.replace(/^\/api/, "") },
};

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: { host: "127.0.0.1", port: 5173, strictPort: true, proxy: api },
  preview: { host: "127.0.0.1", port: 5173, strictPort: true, proxy: api },
});
