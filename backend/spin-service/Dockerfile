FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY core.py app.py notify.py ./
COPY web/ ./web/
RUN useradd --uid 10001 --no-create-home spin
USER 10001:10001
CMD ["gunicorn", "--bind", "127.0.0.1:8765", "--workers", "1", "--threads", "4", "--timeout", "30", "--access-logfile", "-", "app:create_app()"]
