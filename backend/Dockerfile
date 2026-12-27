FROM python:3.13-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 AGENTMESH_DATA_DIR=/data
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
# Runs without root. /data holds the database, the agents' keys and the operator token.
RUN useradd --system --uid 10001 agentmesh && mkdir /data && chown agentmesh /data
USER agentmesh
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=3s --timeout=3s --start-period=20s --retries=10 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"]
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
