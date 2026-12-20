FROM ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f AS uv
FROM python:3.14.10-slim-trixie@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604

# The signed snapshots also fix the transitive Debian dependencies.
RUN rm /etc/apt/sources.list.d/debian.sources \
    && printf '%s\n' \
        'deb [check-valid-until=no] https://snapshot.debian.org/archive/debian/20261216T000000Z/ trixie main' \
        'deb [check-valid-until=no] https://snapshot.debian.org/archive/debian-security/20261216T000000Z/ trixie-security main' \
        > /etc/apt/sources.list.d/processor.list \
    && apt-get -o Acquire::Retries=2 update \
    && apt-get -o Acquire::Retries=2 install -y --no-install-recommends \
        poppler-utils=25.03.0-5+deb13u4 tesseract-ocr=5.5.0-1+b1 \
        tesseract-ocr-eng=1:4.1.0-2 tesseract-ocr-spa=1:4.1.0-2 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/processor
ENV PATH="/opt/processor/.venv/bin:${PATH}" PYTHONDONTWRITEBYTECODE=1 \
    TMPDIR=/tmp HOME=/tmp OMP_THREAD_LIMIT=1
COPY pyproject.toml uv.lock ./
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    uv sync --locked --no-dev --no-cache --no-python-downloads

COPY documents.py native.py ocr.py protocol.py ./processor/

USER 10001:10001
ENTRYPOINT ["/usr/bin/timeout", "--signal=KILL", "120s"]
CMD ["python", "-c", "import pypdf; print(pypdf.__version__)"]
