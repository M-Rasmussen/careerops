FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Fonts for rendered resume PDFs (embedded; nothing else from apt): Liberation Sans (SIL OFL, Arial metrics) for
# resume-render-v1..v3; Carlito (SIL OFL, Calibri metrics) for v4, so a DOCX naming Calibri lays out like the PDF in Word.
RUN apt-get update && apt-get install -y --no-install-recommends fonts-liberation2 fonts-crosextra-carlito \
    && rm -rf /var/lib/apt/lists/*

# Local-development image: includes test dependencies so `pytest` runs in-container.
COPY requirements.txt requirements-dev.txt ./
RUN pip install --root-user-action=ignore -r requirements-dev.txt

COPY . .

# The ChatGPT and Gmail credentials directories: a new named volume copies this owner and mode on first use
RUN useradd --create-home --uid 1000 appuser && chmod +x entrypoint.sh \
    && install -d -o appuser -g appuser -m 700 /var/lib/careerops/chatgpt /var/lib/careerops/gmail
USER appuser

EXPOSE 8000
ENTRYPOINT ["./entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
