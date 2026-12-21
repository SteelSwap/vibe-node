# syntax=docker/dockerfile:1.7
#
# Plutus oracle sidecar: the plutus 1.71.0.0 `uplc` executable (the version
# cardano-node 11.2.4 links) behind a small Flask API. Dependency Sidecar
# pattern (CLAUDE.md). Built locally only; no registry push (rework plan §11 Q1).
#
#   docker compose -f infra/plutus-oracle/compose.yml up -d --build
#
# Everything is pinned: the base image by digest, the release binary by the
# SHA-256 GitHub publishes for it, Flask by version.

# python:3.13-slim (multi-arch index), linux/amd64 because the release binary is x86-64.
FROM --platform=linux/amd64 python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534

# Statically linked x86-64 build attached to the plutus 1.71.0.0 GitHub release
# (tag 1.71.0.0 = commit 261766ad1d582bce8c86bad1af7a3b0e5355b21c, vendor/plutus).
ADD --checksum=sha256:4321c934c8bd7e89899c39a1b3f57e6fcbad34232308aecb55d6fcdb57ceb4e8 \
    https://github.com/IntersectMBO/plutus/releases/download/1.71.0.0/uplc-x86_64-linux-ghc96 \
    /usr/local/bin/uplc
RUN chmod 0755 /usr/local/bin/uplc \
    && pip install --no-cache-dir flask==3.1.3 \
    && useradd --system --home /app oracle

COPY app.py /app/app.py
WORKDIR /app
USER oracle
EXPOSE 8090
HEALTHCHECK --interval=10s --timeout=5s --retries=12 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/health')"
CMD ["python", "app.py"]
