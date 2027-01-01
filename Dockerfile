FROM python:3.14-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONUTF8=1 TZ=Asia/Taipei
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir --only-binary=:all: -r requirements.txt && python -m pip check
COPY dcbot/ ./dcbot/
RUN ln -s /app/private/.env /app/.env && ln -s /app/private/config.toml /app/config.toml
USER 10001:10001
RUN python -m dcbot.container --smoke
HEALTHCHECK --interval=30s --timeout=10s --start-period=120s --retries=3 \
  CMD ["python","-m","dcbot.container","--health"]
CMD ["python","-m","dcbot.container"]
