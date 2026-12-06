FROM node:24-bookworm-slim
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev
COPY server.mjs ./
USER node
ENV FSRS_HOST=0.0.0.0 FSRS_ALLOWED_HOSTS=fsrs,localhost,127.0.0.1
CMD ["node", "server.mjs"]
