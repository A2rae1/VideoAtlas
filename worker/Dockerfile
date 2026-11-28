FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HF_HUB_DISABLE_IMPLICIT_TOKEN=1 OMP_NUM_THREADS=2
ARG DEBIAN_MIRROR=https://mirrors.tuna.tsinghua.edu.cn
RUN sed -i "s|http://deb.debian.org|${DEBIAN_MIRROR}|g" /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::Retries=2 -o Acquire::https::Timeout=20 update \
    && apt-get -o Acquire::Retries=2 -o Acquire::https::Timeout=20 install -y --no-install-recommends ffmpeg libgomp1 libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv==0.11.8
WORKDIR /app/worker
COPY worker/pyproject.toml worker/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --index-url https://pypi.tuna.tsinghua.edu.cn/simple \
    && uv cache clean
COPY worker/src ./src
RUN uv sync --frozen --no-dev --no-editable --index-url https://pypi.tuna.tsinghua.edu.cn/simple \
    && uv cache clean
ENV PATH=/app/worker/.venv/bin:$PATH ATLAS_WORKER_DATA=/data/worker
EXPOSE 8097
CMD ["uvicorn","videoatlas.api:app","--host","0.0.0.0","--port","8097","--log-level","warning"]
