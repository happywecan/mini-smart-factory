FROM python:3.12-slim

WORKDIR /app
RUN pip install --no-cache-dir "simpy>=4.1,<5" "psycopg[binary]>=3.2,<4"
COPY simulator.py live.py live_schema.sql live.html ./fab/

USER nobody
CMD ["python", "fab/live.py"]
