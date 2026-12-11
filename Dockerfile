# IGI LIMS for Cloud Run. Build: docker build -t igi-lims .   Run locally: see docs/CLOUD_RUN.md
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app.py config.py ./
COPY lims ./lims
COPY docker/entrypoint.sh /entrypoint.sh

# Unprivileged user; the app writes only to /tmp (attachment cache).
RUN useradd --uid 10001 --no-create-home lims && chmod 755 /entrypoint.sh
USER lims

ENV PORT=8080
EXPOSE 8080
ENTRYPOINT ["/entrypoint.sh"]
