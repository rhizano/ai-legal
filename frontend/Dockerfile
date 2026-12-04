# syntax=docker/dockerfile:1

# Frontend image: Vite build served by unprivileged nginx, which also
# reverse-proxies /api/* to the backend container (see nginx.conf).

# -----------------------------------------------------------------------------
# Build
# -----------------------------------------------------------------------------
FROM node:22-alpine AS build

WORKDIR /app

COPY package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm \
    npm ci

COPY . .

# VITE_* values are inlined into the bundle at build time. Shell env beats
# .env files in Vite. The default /api keeps the browser on the same origin.
ARG VITE_API_BASE_URL=/api
ARG VITE_DEPLOYMENT_MODE=on_cloud
ENV VITE_API_BASE_URL=$VITE_API_BASE_URL \
    VITE_DEPLOYMENT_MODE=$VITE_DEPLOYMENT_MODE

# vite build only; `npm run typecheck` is a separate CI step.
RUN npm run build

# -----------------------------------------------------------------------------
# Runtime (non-root nginx, listens on 8080)
# -----------------------------------------------------------------------------
FROM nginxinc/nginx-unprivileged:1.28-alpine

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD wget -q -O /dev/null http://127.0.0.1:8080/ || exit 1
