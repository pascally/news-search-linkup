FROM public.ecr.aws/docker/library/python:3.14.9-slim@sha256:35caba83af2fe6da9a5d922f9b0156f21d1246a48278c58a08bd253303ba42e8
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH"
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY src ./src
RUN python -m pip install --no-cache-dir uv==0.13.5 \
    && uv sync --frozen --no-dev --no-editable --compile-bytecode \
    && useradd --uid 10001 --create-home newsapp
COPY scripts ./scripts
COPY eval ./eval
COPY tests/fixtures ./tests/fixtures
RUN python scripts/prepare_model.py
USER newsapp
ENTRYPOINT ["news"]
CMD ["worker"]
