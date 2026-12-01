FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    libopus0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app/klyralink
COPY requirements.txt /app/klyralink/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY . /app/klyralink

EXPOSE 2333
CMD ["python", "-m", "klyralink.main"]
