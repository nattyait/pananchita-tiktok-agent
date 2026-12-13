FROM python:3.12-slim
# libraqm/libfribidi: correct Thai shaping when drawing text with Pillow
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libraqm0 libfribidi0 libglib2.0-0 ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV DATA_DIR=/data FONTS_DIR=/app/fonts PYTHONUNBUFFERED=1
CMD ["python", "-m", "agent.run"]
