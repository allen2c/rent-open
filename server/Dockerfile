# Production web server (server.mjs has no dependencies). Built on the VM by deploy/compose.yml.
FROM node:22.23.2-alpine
WORKDIR /app
COPY server.mjs ./
USER node
EXPOSE 8080
CMD ["node", "server.mjs"]
