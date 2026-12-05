# Dev server for the map site (Vite + the /api/bookmarks endpoint in vite.config.ts).
# The repo is bind-mounted at /app by compose.yaml; only node_modules lives in the image,
# because the host's node_modules has macOS native binaries.
FROM node:22-slim
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
EXPOSE 5173
CMD ["node_modules/.bin/vite", "--host", "0.0.0.0", "--port", "5173", "--strictPort"]
