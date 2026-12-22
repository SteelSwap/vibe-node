# Linux image for the VNODE-18 state-store benchmarks
# (benchmarks/state_store/linux/run_linux.py builds and runs it).
# Same base as benchmarks/value_types/linux (python:3.14-slim, index digest pinned).
# The benchmarks import only the node's own packages and pytest (the golden-test
# helpers the generator reuses); the repository is mounted read-only at run time and
# its package sources are put on PYTHONPATH, so nothing from it is baked in.
FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76

RUN pip install --no-cache-dir pytest==9.0.2

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PYTHONPATH=/repo/packages/vibe-core/src:/repo/packages/vibe-cardano/src
WORKDIR /repo
