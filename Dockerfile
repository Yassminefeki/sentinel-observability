# One image shared by every Sentinel Python service (consumers, detector, analyzer, dashboard).
# The command is chosen per service in the compose files.
FROM python:3.12.16-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY common/ common/
COPY ingestion/ ingestion/
COPY storage/ storage/
COPY detection/ detection/
COPY analysis/ analysis/
COPY dashboard/ dashboard/
COPY experiments/ experiments/

# Source files can arrive without read permission for others (e.g. umask 077): fix them
# so the non-root user can read them.
RUN chmod -R a+rX /app && useradd --create-home --uid 1000 sentinel
USER sentinel

CMD ["python", "-c", "print('Set a command for this service in the compose file.')"]
