FROM python:3.13-slim-bookworm
WORKDIR /app
ENV PYTHONUNBUFFERED=1 DATABASE_PATH=/data/world.db
COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt
COPY deploy/install_zhihu_cli.py /tmp/install_zhihu_cli.py
RUN python /tmp/install_zhihu_cli.py && rm /tmp/install_zhihu_cli.py
COPY backend /app/backend
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
