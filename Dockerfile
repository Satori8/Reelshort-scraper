FROM python:3.13-slim

WORKDIR /app

# Install uv
RUN pip install uv --no-cache-dir

# Install dependencies (cached layer)
COPY pyproject.toml .
RUN uv sync --no-dev

# Copy source code
COPY reelspy/ ./reelspy/
COPY main.py .

# Default command
ENTRYPOINT ["uv", "run", "python", "main.py"]
CMD []
