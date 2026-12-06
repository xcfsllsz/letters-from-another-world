FROM node:22-bookworm-slim AS web
WORKDIR /build
ENV BACKEND_ORIGIN=http://127.0.0.1:8000 NEXT_TELEMETRY_DISABLED=1
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends libstdc++6 && rm -rf /var/lib/apt/lists/*
COPY --from=web /usr/local/bin/node /usr/local/bin/node
WORKDIR /app
ENV PYTHONUNBUFFERED=1 NODE_ENV=production NEXT_TELEMETRY_DISABLED=1
COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt
COPY deploy/install_zhihu_cli.py /tmp/install_zhihu_cli.py
RUN python /tmp/install_zhihu_cli.py && rm /tmp/install_zhihu_cli.py
COPY backend /app/backend
COPY deploy/cloudbase_start.py /app/cloudbase_start.py
COPY --from=web /build/.next/standalone /app/web
COPY --from=web /build/.next/static /app/web/.next/static
COPY --from=web /build/public /app/web/public
EXPOSE 8080
CMD ["python", "/app/cloudbase_start.py"]
