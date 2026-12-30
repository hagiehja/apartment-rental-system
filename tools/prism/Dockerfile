FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONUTF8=1 PRISM_CONTAINER=1
COPY requirements-services.txt .
RUN python -m pip install --no-cache-dir --disable-pip-version-check -r requirements-services.txt
COPY prism ./prism
COPY examples ./examples
COPY benchmarks ./benchmarks
COPY tests ./tests
USER 10001:10001
EXPOSE 8765
CMD ["python", "-m", "prism", "serve"]
