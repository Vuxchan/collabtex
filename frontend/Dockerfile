# syntax=docker/dockerfile:1.7
# Builds the SPA and serves it with Nginx, which also reverse-proxies the API
# and the WebSocket endpoints (deploy/nginx/collabtex.conf).
FROM node:22-alpine AS build
WORKDIR /src
COPY package.json package-lock.json ./
# Optional extra CA for builds behind a TLS-intercepting proxy (see backend/Dockerfile).
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -s /run/secrets/extra_ca ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/extra_ca; fi; \
    npm ci --no-audit --no-fund
COPY . .
RUN npm run build

FROM nginx:1.29-alpine
COPY --from=build /src/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
HEALTHCHECK --interval=15s --timeout=3s CMD wget -qO- http://127.0.0.1/nginx-health || exit 1
