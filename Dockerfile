FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CLEARED_SETTINGS_PATH=/app/data/settings.toml

WORKDIR /app

RUN groupadd --gid 10001 cleared \
    && useradd --uid 10001 --gid cleared --create-home --shell /usr/sbin/nologin cleared \
    && install -d -o cleared -g cleared /app/data /imports \
    && install -o cleared -g cleared -m 0644 /dev/null /app/data/.volume-sentinel

COPY requirements.txt ./
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt

COPY --chown=cleared:cleared app ./app
COPY --chown=cleared:cleared static ./static
COPY --chown=cleared:cleared config ./config

USER cleared

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3).close()"]

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
