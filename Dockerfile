FROM python:3.11-slim

WORKDIR /app

# tzdata is not guaranteed in slim images, and every scheduled session resolves
# ZoneInfo("Asia/Hong_Kong") / ZoneInfo("America/New_York"). Without it the
# scheduler raises at startup and nothing ever runs.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

# deps first for layer caching
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir -e . -i https://pypi.tuna.tsinghua.edu.cn/simple

ENV HOST=0.0.0.0 PORT=8000 PYTHONUNBUFFERED=1
EXPOSE 8000

# Proposal database and symbol cache live here; mounted from the host so a
# container rebuild doesn't discard pending proposals.
VOLUME ["/app/data"]

CMD ["python", "-m", "src.web.app"]
