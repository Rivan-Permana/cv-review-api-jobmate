# Gunakan base image Python resmi.
FROM python:3.9-slim

# Tetapkan direktori kerja di dalam container.
WORKDIR /app

# Install system dependencies untuk Tesseract OCR
RUN apt-get update && apt-get install -y \
    tesseract-ocr \
    tesseract-ocr-eng \
    tesseract-ocr-ind \
    libtesseract-dev \
    && rm -rf /var/lib/apt/lists/*

# Salin file requirements.txt terlebih dahulu untuk memanfaatkan caching layer Docker.
COPY requirements.txt requirements.txt

# Instal dependensi Python.
RUN pip install --no-cache-dir -r requirements.txt

# Salin kode aplikasi ke dalam direktori kerja.
COPY main.py .

# Tetapkan perintah default untuk menjalankan aplikasi menggunakan Gunicorn.
# Cloud Run akan secara otomatis menyediakan variabel lingkungan PORT.
CMD exec gunicorn --bind :$PORT --workers 1 --threads 8 --timeout 0 main:app
