FROM python:3.11-slim

WORKDIR /app

# deps first for layer caching
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir -e . -i https://pypi.tuna.tsinghua.edu.cn/simple

ENV HOST=0.0.0.0 PORT=8000
EXPOSE 8000

# symbol index cache persists via volume
VOLUME ["/app/data"]

CMD ["python", "-m", "src.web.app"]
