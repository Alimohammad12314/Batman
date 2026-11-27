FROM python:3.12-slim
RUN pip install --no-cache-dir fastapi==0.165.0 uvicorn==0.54.0 httpx==0.29.0 "psycopg[binary]==3.3.9" \
    prometheus-client==0.26.0 docker==7.2.0
WORKDIR /app
COPY . /app
