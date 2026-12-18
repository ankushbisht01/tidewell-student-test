# Reference container: every gate is officially measured inside this image.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends make libgomp1 \
    && rm -rf /var/lib/apt/lists/*
ENV OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 PYTHONUNBUFFERED=1
WORKDIR /kit
COPY pyproject.toml ./
COPY tidewell ./tidewell
RUN pip install --no-cache-dir -e ".[ml]"
# Extra packages your solution needs: list them, pinned, in requirements-solution.txt
COPY requirements-solution.tx[t] ./
RUN if [ -f requirements-solution.txt ]; then pip install --no-cache-dir -r requirements-solution.txt; fi
COPY . .
ENTRYPOINT ["python", "-m", "tidewell"]
