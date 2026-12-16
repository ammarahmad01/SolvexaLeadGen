FROM python:3.11-slim

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
COPY config ./config
COPY tests/fixtures ./tests/fixtures

RUN python -m pip install --no-cache-dir .

CMD ["python", "-m", "uvicorn", "solvexa_leadgen.review.app:create_review_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
