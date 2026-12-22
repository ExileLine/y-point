# Y-Point Pre-built Business Python Sandbox Image (Solution 1)
# Build:
#   bash scripts/build_sandbox_image.sh
#   bash scripts/build_sandbox_image.sh --mirror   # Tsinghua PyPI mirror for mainland China

FROM python:3.12-slim

ARG PIP_INDEX_URL=https://pypi.org/simple

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MPLBACKEND=Agg

RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-wqy-zenhei \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --index-url "${PIP_INDEX_URL}" \
    pandas \
    numpy \
    openpyxl \
    tabulate \
    python-docx \
    pypdf \
    markdown \
    httpx \
    beautifulsoup4 \
    lxml \
    pydantic \
    matplotlib \
    pillow \
    python-dateutil \
    pytz \
    pyyaml \
    docxtpl \
    jsonschema

WORKDIR /workspace
