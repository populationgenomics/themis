# web

The IAP-fronted web surface — the Next.js app (UI + BFF) served on Cloud Run as `themis-web`. See
[`docs/design/frontend-framework.md`](../../docs/design/frontend-framework.md) for the framework and web-tier design,
and [`docs/design/agent-runtime.md`](../../docs/design/agent-runtime.md) for the session/trace data flow it surfaces.

## Stack

- **Next.js** (App Router) on the **Bun** runtime
- **Biome** for lint + format (`biome check` / `biome format`)
- **Tailwind CSS + shadcn/ui** — copy-in components, added via `shadcn add` into `src/components/ui`
- **TanStack Query** for client data fetching (provider in `src/app/providers.tsx`)

## Layout

| Path                   | Holds                                                                                  |
| ---------------------- | -------------------------------------------------------------------------------------- |
| `src/app`              | App Router routes, root layout, page tree                                              |
| `src/app/api`          | The BFF's inbound surface: the Connect data API under `rpc/`, plus the `healthz` probe |
| `src/server/rpc`       | The Connect router: adapter, interceptors, and the Workbench implementation            |
| `src/components/ui`    | shadcn/ui copy-in components                                                           |
| `src/lib`              | Shared helpers (`cn`, …)                                                               |
| `src/widgets/examples` | The widget browser's example payloads, in protobuf text format                         |

## Develop

The app is a member of the Bun workspace at the repository root ([`package.json`](../../package.json)), which holds the
lockfile and the release-age gate.

```bash
bun install      # installs the whole workspace, from here or from the repository root
bun dev          # http://localhost:3000
bun run lint     # biome check
bun run typecheck
bun run build    # standalone output
```

To try a widget against example payloads locally, run the widget browser: `THEMIS_BACKEND=fixture bun run dev`, then
<http://localhost:3000/dev/widgets> ([`docs/runbooks/widget-browser.md`](../../docs/runbooks/widget-browser.md)).

## Deploy

CI builds the `themis/web` image (tagged with the commit SHA) from [`Dockerfile`](Dockerfile), with the repository root
as the build context, and `infra`'s Pulumi program points the Cloud Run service at it. The image runs the Next.js
`standalone` server on Bun, listening on Cloud Run's `$PORT`.
