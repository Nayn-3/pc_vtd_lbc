FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Europe/Paris

WORKDIR /app
COPY pyproject.toml README.md ./
COPY pc_bot ./pc_bot
RUN pip install .

# config/ (config.yaml), data/ (base SQLite) et logs/ sont montés depuis l'hôte.
CMD ["python", "-m", "pc_bot", "run"]
