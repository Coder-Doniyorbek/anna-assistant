# Anna — Telegram userbot (worker: HTTP port ochmaydi)
# instagrapi uchun Python 3.11+ kerak
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MALLOC_ARENA_MAX=2 \
    TZ=Asia/Tashkent

WORKDIR /app

# ffmpeg va deno pip orqali keladi (imageio-ffmpeg, deno) — tizim paketlari shart emas
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# Hosting health-check uchun: main.py 0.0.0.0:$PORT da «OK» qaytaradi (platforma PORT bersa — o'shasi)
ENV PORT=8080
EXPOSE 8080

# Barcha sozlamalar (API_ID, API_HASH, SESSION_STRING, BOT_TOKEN, GOOGLE_* ...)
# servis panelidagi Environment o'zgaruvchilari orqali beriladi — .env image'ga kirmaydi
CMD ["python", "main.py"]
