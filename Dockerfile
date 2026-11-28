FROM python:3.12-slim

# Run as an ordinary user and keep the database in a separate volume at /data
RUN useradd --system --uid 10001 app && mkdir /data && chown app:app /data
WORKDIR /app
COPY store.py server.py seed.py ./
COPY static ./static
USER app

ENV MALL_DB=/data/mall.sqlite MALL_HOST=0.0.0.0 MALL_PORT=8080 PYTHONUNBUFFERED=1
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=3s --retries=3 \
  CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/health', timeout=2)"
CMD ["python", "server.py"]
