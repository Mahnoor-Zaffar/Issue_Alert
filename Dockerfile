FROM python:3.14-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p data

EXPOSE 8090

CMD ["sh", "-c", "\
  python -m daemon.main & \
  exec uvicorn api.main:app --host 127.0.0.1 --port 8090 \
"]
