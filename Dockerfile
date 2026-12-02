FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libsndfile1 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY masterdeck masterdeck
COPY web web
ENV HOST=0.0.0.0 PORT=8790 MASTERDECK_DATA=/data
VOLUME /data
EXPOSE 8790
CMD ["python", "-m", "masterdeck.server"]
