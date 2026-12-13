# Snaggit AI v2 — test service (Telegram Mini App + API + PDF worker). Production bot keeps using /Dockerfile.
FROM python:3.11-slim
WORKDIR /app
COPY app_v2/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py generate_v5_newtempl.py ./
COPY tpl_v2/ ./tpl_v2/
COPY fonts/ ./fonts/
COPY app_v2/ ./app_v2/
RUN mkdir -p /app/data/photos /app/data/backups && ln -sf /app/fonts /app/data/fonts && ln -sf /app/tpl_v2 /app/data/tpl_v2
ENV REPORT_DIR=/app/data ASSETS_DIR=/app TPL_DIR=/app/tpl_v2 FONTS_DIR=/app/fonts
CMD ["sh", "-c", "python -m uvicorn app_v2.server:app --host 0.0.0.0 --port ${PORT:-8080}"]
