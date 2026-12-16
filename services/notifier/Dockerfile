# Build stage: deps go into a venv so the runtime image carries no pip cache or build tools.
FROM public.ecr.aws/docker/library/python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS build
RUN python -m venv /opt/venv
COPY requirements.txt .
RUN /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

FROM public.ecr.aws/docker/library/python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
COPY --from=build /opt/venv /opt/venv
WORKDIR /app
COPY app/ app/
# ECS copies this path's permissions (world-writable /tmp) into the task volume mounted
# there; without VOLUME the mount is root-only and the non-root app cannot write.
VOLUME ["/tmp"]
USER 10001:10001
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1
# OpenTelemetry traces, off unless the environment sets an exporter (ECS sends them to the
# X-Ray collector sidecar). X-Ray-format trace IDs; health checks are not traced.
ENV OTEL_TRACES_EXPORTER=none OTEL_METRICS_EXPORTER=none OTEL_LOGS_EXPORTER=none \
    OTEL_PYTHON_ID_GENERATOR=xray OTEL_PYTHON_FASTAPI_EXCLUDED_URLS=health
EXPOSE 8000
CMD ["opentelemetry-instrument", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
