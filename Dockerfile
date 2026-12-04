FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Tashkent

WORKDIR /app

COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY . .

# Anna — doimiy ishlaydigan dastur (web-server emas): port kerak emas.
# Sozlamalar serverning Environment variables bo'limidan olinadi (.env GitHub'da yo'q).
CMD ["python", "main.py"]
