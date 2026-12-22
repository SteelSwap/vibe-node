# Linux image for the VNODE-18 state-store benchmarks
# (benchmarks/state_store/linux/run_linux.py builds and runs it).
# Same base as benchmarks/value_types/linux (python:3.14-slim, index digest pinned).
# The benchmarks import the node's own packages, the cbor2 fork they decode with
# (#197: vibe.cardano.binary.reader imports it; the same release wheel the lock file
# pins, pyproject.toml's cbor2-fork index) and pytest (the golden-test helpers the
# generator reuses); the repository is mounted read-only at run time and its package
# sources are put on PYTHONPATH, so nothing from it is baked in.
FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76

RUN pip install --no-cache-dir pytest==9.0.2 \
 && pip install --no-cache-dir --no-index \
      --find-links https://github.com/theeldermillenial/cbor2/releases/expanded_assets/6.1.5.post5 \
      cbor2==6.1.5.post5

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PYTHONPATH=/repo/packages/vibe-core/src:/repo/packages/vibe-cardano/src
WORKDIR /repo
