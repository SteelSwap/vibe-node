# Linux image for the A1 UTxO-store and account-map scaling benchmarks
# (benchmarks/value_types/linux/run_linux.py builds and runs it).
# The python:3.14-slim index digest is pinned; numpy and pyarrow match uv.lock.
# The repository and the Haskell tables are mounted read-only at run time; nothing
# from them is baked into the image.
FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76

RUN pip install --no-cache-dir numpy==2.4.3 pyarrow==23.0.1

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /repo/benchmarks/value_types
