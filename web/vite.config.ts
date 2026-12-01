import { defineConfig } from 'vite';

// In development the API runs on :8000 (uvicorn); the page calls it through this proxy, so it
// works the same when FastAPI serves the built page from one origin.
export default defineConfig({
  server: {
    port: 5173,
    proxy: { '/api': 'http://localhost:8000' },
  },
});
