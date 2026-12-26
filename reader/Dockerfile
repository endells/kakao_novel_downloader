FROM mcr.microsoft.com/playwright/python:v1.62.0-noble
RUN apt-get update && apt-get install -y --no-install-recommends fonts-noto-cjk tesseract-ocr tesseract-ocr-kor tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir playwright==1.62.0 "Pillow>=11,<14"
COPY worker.py /app/worker.py
ENV OMP_THREAD_LIMIT=1 HOME=/tmp PYTHONDONTWRITEBYTECODE=1
USER pwuser
CMD ["python", "/app/worker.py"]
