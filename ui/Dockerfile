# ops-agent UI: Next.js + CopilotKit front end (derived from CopilotKit's Open Intelligent UI), pointed at the agent's AG-UI endpoint.
FROM node:22-alpine AS base

FROM base AS deps
RUN apk add --no-cache libc6-compat && corepack enable && corepack prepare pnpm@9.0.0 --activate
WORKDIR /app
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml turbo.json ./
COPY apps/app/package.json ./apps/app/
RUN pnpm install --frozen-lockfile

FROM base AS builder
RUN corepack enable && corepack prepare pnpm@9.0.0 --activate
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY --from=deps /app/apps/app/node_modules ./apps/app/node_modules
COPY . .
# Browser-reachable KiwiFS URL for KB links. NEXT_PUBLIC_* is inlined at build time: pass --build-arg (empty = no links).
ARG NEXT_PUBLIC_KIWI_URL=""
ENV NEXT_PUBLIC_KIWI_URL=$NEXT_PUBLIC_KIWI_URL NEXT_TELEMETRY_DISABLED=1
RUN cd apps/app && pnpm build

FROM base AS runner
WORKDIR /app
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 DO_NOT_TRACK=1 PORT=3000 HOSTNAME=0.0.0.0
RUN addgroup --system --gid 1001 nodejs && adduser --system --uid 1001 nextjs
COPY --from=builder /app/apps/app/public ./apps/app/public
COPY --from=builder --chown=nextjs:nodejs /app/apps/app/.next/standalone ./
COPY --from=builder --chown=nextjs:nodejs /app/apps/app/.next/static ./apps/app/.next/static
# ops-server.cjs wraps server.js and stamps each request with its real TCP peer (identity hardening).
COPY --from=builder --chown=nextjs:nodejs /app/apps/app/ops-server.cjs ./apps/app/ops-server.cjs
USER nextjs
EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=5s CMD wget -qO- http://127.0.0.1:3000/api/health || exit 1
CMD ["node", "apps/app/ops-server.cjs"]
