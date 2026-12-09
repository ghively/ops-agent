FROM python:3.13-slim
RUN useradd -u 1000 -m agent && mkdir -p /data/sessions && chown agent /data/sessions
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py panels.py ops_tools.py kb_save.py checks.py index.html ./
USER agent
EXPOSE 8080
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"]
