# Versão site em Docker. Build:  docker build -t baixador .
# Rodar:  docker run -p 5000:5000 -v %cd%/downloads:/app/downloads baixador
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg curl unzip ca-certificates \
 && curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
RUN pip install --no-cache-dir flask "yt-dlp[default]" gallery-dl requests beautifulsoup4 Pillow
COPY . .
ENV HOST=0.0.0.0 PORT=5000
EXPOSE 5000
CMD ["python", "server.py"]
