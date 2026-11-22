FROM mcr.microsoft.com/playwright/python:v1.49.0-noble

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    BROWSER_PROFILE_DIR=/data/browser_profile \
    BROWSER_HOST=0.0.0.0 \
    BROWSER_PORT=8765 \
    BROWSER_HEADLESS=true

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY server.py /app/server.py
COPY selector_fallbacks.py /app/selector_fallbacks.py

RUN mkdir -p /data/browser_profile \
    && (id -u pwuser >/dev/null 2>&1 || useradd -m -u 1000 pwuser) \
    && chown -R pwuser:pwuser /app /data/browser_profile

VOLUME ["/data/browser_profile"]

USER pwuser

EXPOSE 8765

HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=3)" || exit 1

CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8765"]
