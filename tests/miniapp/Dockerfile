FROM python:3.13-slim
RUN pip install --no-cache-dir "psycopg[binary]==3.3.2"
WORKDIR /app
COPY . .
CMD ["python", "-u", "app.py"]
