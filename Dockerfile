FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 1000 user \
    && mkdir -p /app /data /tmp/sestompe_live /tmp/sestompe_previews \
    && chown -R user:user /app /data /tmp/sestompe_live /tmp/sestompe_previews \
    && chmod -R 775 /data

WORKDIR /app

COPY --chown=user:user requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=user:user app.py user_auth.py cloud_backup.py direct_recorder.py session.py temp_email_register.py hf_state_sync.py ./
COPY --chown=user:user templates ./templates
COPY --chown=user:user static ./static
COPY --chown=user:user seed ./seed

USER user

ENV HOME=/home/user
ENV PYTHONUNBUFFERED=1
ENV PORT=7860
ENV SESTOMPE_DATA_DIR=/data
EXPOSE 7860

CMD ["sh", "-c", "gunicorn --bind 0.0.0.0:${PORT:-7860} --workers 1 --threads 8 --timeout 300 app:app"]
