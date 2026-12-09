# 轻量镜像：混元 hy4-flash + 元宝搜索均为云端 API，纯 Python 依赖，无需系统库
FROM python:3.12-slim

# 国内构建可加：--build-arg UV_DEFAULT_INDEX=https://mirrors.aliyun.com/pypi/simple
ARG UV_DEFAULT_INDEX=https://pypi.org/simple
ENV UV_DEFAULT_INDEX=${UV_DEFAULT_INDEX} \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    XHS_MCP_URL=http://127.0.0.1:18060/mcp

RUN pip install --no-cache-dir uv

WORKDIR /app

COPY pyproject.toml uv.lock ./

RUN uv sync --frozen --no-dev

ENV PATH="/app/.venv/bin:$PATH"

COPY xhs_price ./xhs_price

ENTRYPOINT ["python", "-m", "xhs_price"]
