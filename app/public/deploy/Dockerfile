#  Build with a minimal context containing ONLY the runtime sources bound by the image record:
#  app/public/*.py, app/public_ask/*.py and app/backend/ask_nl.py — never the repository.
#  Staging supplies an inspected immutable base reference and records it in release.json.
ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE}
RUN python -m pip install --no-cache-dir uvicorn==0.52.3 h11==0.16.0 click==8.4.2
WORKDIR /srv
COPY app/public/*.py /srv/app/public/
#  The ask worker and its egress proxy run from this same image in their own containers.
COPY app/public_ask/*.py /srv/app/public_ask/
COPY app/backend/ask_nl.py /srv/app/backend/ask_nl.py
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 65532:65532
CMD ["python", "-m", "uvicorn", "app.public.main:factory", "--factory", "--uds", "/run/public/api.sock", "--no-proxy-headers", "--workers", "1", "--limit-concurrency", "64", "--timeout-keep-alive", "5", "--timeout-graceful-shutdown", "5", "--no-access-log", "--log-level", "warning"]
