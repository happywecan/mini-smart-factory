"""
訂閱 factory/drives/risk，寫進 PostgreSQL 的 drive_risk 表（表不存在會自動建立）。

用法：python drives/subscriber.py
"""
import json
import os
from pathlib import Path

import paho.mqtt.client as mqtt
import psycopg
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

TOPIC = "factory/drives/risk"
DB_DSN = (
    f"host={os.getenv('POSTGRES_HOST', 'localhost')} "
    f"port={os.getenv('POSTGRES_PORT', '5432')} "
    f"user={os.getenv('POSTGRES_USER', 'factory')} "
    f"password={os.getenv('POSTGRES_PASSWORD', 'factory_dev')} "
    f"dbname={os.getenv('POSTGRES_DB', 'factory')}"
)

CREATE_SQL = """
CREATE TABLE IF NOT EXISTS drive_risk (
    week          date NOT NULL,
    serial_number text NOT NULL,
    model         text NOT NULL,
    score         double precision NOT NULL,
    examples      integer NOT NULL,   -- 模型當週看過幾顆故障硬碟
    smart_5       double precision,
    smart_187     double precision,
    smart_197     double precision,
    smart_198     double precision,
    fail_date     date,               -- 事後答案，只用來驗證預測
    PRIMARY KEY (week, serial_number)
)
"""

UPSERT_SQL = """
INSERT INTO drive_risk (week, serial_number, model, score, examples,
                        smart_5, smart_187, smart_197, smart_198, fail_date)
VALUES (%(week)s, %(serial_number)s, %(model)s, %(score)s, %(examples)s,
        %(smart_5)s, %(smart_187)s, %(smart_197)s, %(smart_198)s, %(fail_date)s)
ON CONFLICT (week, serial_number) DO UPDATE SET score = EXCLUDED.score, examples = EXCLUDED.examples
"""


def save(message: dict):
    shared = {k: message[k] for k in ("week", "model", "examples")}
    with psycopg.connect(DB_DSN, connect_timeout=3) as db:  # 一週一個交易
        db.execute(CREATE_SQL)
        db.cursor().executemany(UPSERT_SQL, [{**shared, **d} for d in message["drives"]])


def main():
    with psycopg.connect(DB_DSN, connect_timeout=3) as db:
        db.execute(CREATE_SQL)

    def on_connect(client, userdata, flags, rc, props):
        client.subscribe(TOPIC, qos=1)
        print(f"[drives] listening on {TOPIC}. Ctrl+C to stop.", flush=True)

    def on_message(client, userdata, msg):
        try:
            message = json.loads(msg.payload)
            save(message)
            print(f"[drives] saved {message['week']}: {len(message['drives'])} drives", flush=True)
        except Exception as e:  # 一則壞訊息或 DB 暫時斷線不該讓程式停掉
            print(f"[drives] not saved: {e.__class__.__name__}: {e}", flush=True)

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="drive-subscriber")
    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(os.getenv("MQTT_HOST", "localhost"), int(os.getenv("MQTT_PORT", "1883")))
    try:
        client.loop_forever()
    except KeyboardInterrupt:
        client.disconnect()


if __name__ == "__main__":
    main()
