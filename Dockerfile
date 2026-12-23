# BayOne VALIQE: one image, two roles (DEP-06). Not built or run in the repository's own checks.
#
#   docker build --target portal -t valiqe-portal .
#   docker build --target worker -t valiqe-worker .
#   (each also needs --build-context selfheal=<the self-healing repository's folder>: it is required, see below)
#
# The portal listens on 8765 inside the container, behind a reverse proxy (--behind-proxy, the portal stage below).
# Its first start needs two things, or it refuses to start and says which: the first administrator (sign-in on),
# made once with the create-admin command, and the proxy's address in QEIP_TRUSTED_PROXIES. docker-compose.yml shows
# both for a local trial; elsewhere put a TLS reverse proxy in front and name it (docs/DEPLOYMENT.md, Containers).
# The worker needs the browsers, so only it installs them; the portal's PDF export needs them too, so a portal
# that exports PDFs is built from the worker target (--target worker) with the portal command.

FROM python:3.14-slim AS base
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PYTHONPATH=/app/agent/intelligence
WORKDIR /app
# the hashed lock: pip refuses any package whose file hash differs. No -c here: --require-hashes wants every package
# pinned in the file, and the lock already pins certifi and setuptools above the floors in pyproject.toml
# (a test checks that).
COPY requirements-lock-hashes.txt ./
RUN pip install --require-hashes -r requirements-lock-hashes.txt
COPY agent ./agent
COPY VERSION ./
# self-healing is required (NEW-83): its own repository, never from an index. Build with the repository as a named
# context:  docker build --build-context selfheal=../selfheal --target portal -t valiqe-portal .
# It lands at /selfheal, where the setting selfheal.folder (default ../selfheal from /app) finds it.
# only the package: its .git, spike, tests and examples stay out of the image
#COPY --from=selfheal selfheal /selfheal/selfheal
COPY selfheal /selfheal/selfheal
RUN useradd --create-home valiqe && mkdir -p /data && chown valiqe /data
USER valiqe
VOLUME ["/data"]

FROM base AS portal
EXPOSE 8765
# jobs are queued for workers: the portal does not run them itself
ENV QE_JOBS_RUN_HERE=0
# The container's network address over plain HTTP: allowed only behind a proxy named in QEIP_TRUSTED_PROXIES, with
# sign-in on (the start-up check; a test runs this command and docker-compose.yml's settings through it).
CMD ["python", "agent/intelligence/run_platform.py", "--host", "0.0.0.0", "--port", "8765", "--data", "/data", "--behind-proxy"]

FROM base AS worker
USER root
RUN python -m playwright install --with-deps chromium
USER valiqe
ENV QE_JOBS_RUN_HERE=0
CMD ["python", "-m", "qeip", "worker", "--data", "/data"]
