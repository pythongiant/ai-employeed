// 127.0.0.1 not localhost — Node resolves localhost to ::1 (IPv6) first,
// but uvicorn binds IPv4 by default, which makes the proxy ECONNREFUSED.
const API_BASE = process.env.API_BASE ?? "http://127.0.0.1:8000";

export default {
  async rewrites() {
    return [
      // Proxy /api/* to the FastAPI backend so the browser never sees CORS.
      // Override in prod by setting API_BASE.
      { source: "/api/:path*", destination: `${API_BASE}/:path*` },
    ];
  },
};
