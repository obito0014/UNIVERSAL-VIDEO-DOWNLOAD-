FROM python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -U -r requirements.txt
COPY . .
ENV MAX_VIDEOS=300
# 1 worker zaroori hai: jobs memory mein rehte hain
CMD gunicorn -w 1 --threads 8 --timeout 0 -b 0.0.0.0:${PORT:-5000} app:app
