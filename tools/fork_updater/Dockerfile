FROM python:3.12-alpine
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY scheduler.py /app/scheduler.py
RUN mkdir -p /data /queue && chown -R 65532:65532 /app /data /queue
USER 65532:65532
ENTRYPOINT ["python", "/app/scheduler.py"]
