FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY frontend ./frontend
COPY alembic.ini ./
COPY migrations ./migrations
RUN useradd --create-home appuser \
    && install -d -m 700 -o appuser -g appuser /app/.sessions /app/.local_data \
    && chmod -R a+rX /app/migrations /app/alembic.ini
USER appuser
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
