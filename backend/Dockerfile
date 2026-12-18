FROM python:3.12-slim
ARG INSTALL_DEV=false
WORKDIR /app
COPY . .
RUN if [ "$INSTALL_DEV" = "true" ]; then pip install --no-cache-dir '.[dev]'; else pip install --no-cache-dir .; fi \
    && useradd --uid 10001 --create-home appuser
USER appuser
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
