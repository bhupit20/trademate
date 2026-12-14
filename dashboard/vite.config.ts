import { defineConfig, type ProxyOptions } from "vite";
import react from "@vitejs/plugin-react";
import type { ClientRequest, IncomingMessage } from "http";

// The dev server is the stand-in for Caddy: it turns the dashboard header
// back into Authorization before the engine sees the request.
function engineAuth(): ProxyOptions["configure"] {
  return (proxy) => {
    proxy.on("proxyReq", (proxyReq: ClientRequest, req: IncomingMessage) => {
      const header = req.headers["x-trademate-authorization"];
      if (!header) return;
      const value = Array.isArray(header) ? header[0] : header;
      if (value) proxyReq.setHeader("Authorization", value);
      proxyReq.removeHeader("x-trademate-authorization");
    });
  };
}

function proxy(target: string, rewrite?: ProxyOptions["rewrite"]): ProxyOptions {
  return {
    target,
    changeOrigin: true,
    rewrite,
    configure: engineAuth(),
  };
}

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    proxy: {
      "/stocks-api": proxy("http://127.0.0.1:8081", (path) => path.replace(/^\/stocks-api/, "") || "/"),
      "/signals-api": proxy("http://127.0.0.1:8083", (path) => path.replace(/^\/signals-api/, "") || "/"),
      "/api": proxy("http://127.0.0.1:8080"),
    },
  },
});
