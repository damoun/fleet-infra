FROM ghcr.io/astral-sh/uv:0.13.9@sha256:d3b601f0c7b118bc1753febf7c41cc80981df678445e0254284eecf84db79a7d AS uv

FROM docker.io/library/python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS build
COPY --from=uv /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
ADD https://github.com/rldiao/mealie-mcp-server.git#86ebf379536cf2b3a07c2007798db02894c51f21 /app
WORKDIR /app
# Upstream uv.lock pins vulnerable versions.
RUN uv lock \
        --upgrade-package 'mcp==1.30.0' \
        --upgrade-package 'starlette==1.10.0' \
        --upgrade-package 'python-multipart==0.0.33' \
        --upgrade-package 'anyio==4.16.0' \
        --upgrade-package 'certifi==2026.10.23' \
    && uv sync --locked --no-dev

FROM docker.io/library/python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
COPY --from=build /app/.venv /app/.venv
COPY --from=build /app/src /app/src
ENV PATH=/app/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    MCP_TRANSPORT=streamable-http MCP_HOST=0.0.0.0 MCP_PORT=8765
WORKDIR /app
USER 1000:1000
EXPOSE 8765
ENTRYPOINT ["python", "src/server.py"]
