# SwarmGuard AI — Frontend Console

React 19 + TypeScript + Vite operations console for SwarmGuard AI.

## Local Development

```bash
npm ci
npm run dev
```

The Vite dev server proxies `/api` to `http://localhost:8000` and `/ws` to
`ws://localhost:8000` to match nginx's same-origin setup in production.

## Checks & Build

```bash
npm run lint
npm run typecheck
npm run test
npm run build
```

See the root [README](../README.md) and [Operations Guide](../docs/OPERATIONS.md)
for full-stack Docker setup, TLS/mTLS configuration, and environment variables.
