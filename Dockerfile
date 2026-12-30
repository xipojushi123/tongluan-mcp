FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

RUN pip install --no-cache-dir tongluan-mcp==0.2.0

LABEL io.modelcontextprotocol.server.name="cn.com.ivyivy/tongluan-mcp"

# stdio MCP Server；工具列表无需凭据即可应答，实际调用时需要 TONGLUAN_API_KEY
ENTRYPOINT ["tongluan-mcp"]
