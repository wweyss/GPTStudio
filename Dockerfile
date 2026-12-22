FROM python:3.12-slim

WORKDIR /app

# ffmpeg: long-video segments and the reel assembly (video_stitch.py); DejaVu: Cyrillic burned-in subtitles
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
# Defence in depth: secrets must never be baked into an image layer.
RUN rm -f /app/.env /app/.env.* && rm -rf /app/.git

CMD ["python", "main.py"]
