FROM python:3.12-slim

WORKDIR /app
COPY requirements-mcp.txt .
RUN pip install --no-cache-dir -r requirements-mcp.txt

COPY __init__.py core.py llm.py schema_doc.py sql_guard.py mcp_server.py ./agent/
RUN mkdir agent/audit && chown nobody agent/audit

USER nobody
ENV PYTHONUNBUFFERED=1
EXPOSE 8100
CMD ["python", "-m", "agent.mcp_server"]
