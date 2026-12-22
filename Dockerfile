# Server render-gpu: antrean, dashboard, pengirim job ke RunPod Serverless.
# Jalan di server imeijistudio (bukan di RunPod). Lihat docker-compose.yml.
FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1
# ffprobe: cek media sebelum job dikirim (worker berbayar tidak menyala untuk file rusak).
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app/ ./app/

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "47210"]
