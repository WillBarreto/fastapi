FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y \
    gcc \
    postgresql-client \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

COPY requirements-test.txt .
RUN pip install --no-cache-dir -r requirements-test.txt
COPY . .

EXPOSE 8080

# Comando por defecto si Railway no proporciona uno
CMD ["python", "main.py"]
