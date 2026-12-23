"""
訂閱 factory/oee/minutes，寫進 PostgreSQL 的 oee_minute 表（表不存在會自動建立）。
每次收到某台機器的資料，會取代那台的舊紀錄，所以模擬器可以重複執行。

用法：python oee/subscriber.py
"""
import json
import os
from pathlib import Path

import paho.mqtt.client as mqtt
import psycopg
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

TOPIC = "factory/oee/minutes"
DB_DSN = (
    f"host={os.getenv('POSTGRES_HOST', 'localhost')} "
    f"port={os.getenv('POSTGRES_PORT', '5432')} "
    f"user={os.getenv('POSTGRES_USER', 'factory')} "
    f"password={os.getenv('POSTGRES_PASSWORD', 'factory_dev')} "
    f"dbname={os.getenv('POSTGRES_DB', 'factory')}"
)

CREATE_SQL = """
CREATE TABLE IF NOT EXISTS oee_minute (
    machine  text        NOT NULL,
    ts       timestamptz NOT NULL,
    state    text        NOT NULL,   -- 生產中 / 故障 / 缺料 / 換線
    produced integer     NOT NULL,
    defects  integer     NOT NULL,
    ideal    integer     NOT NULL,   -- 全速時每分鐘應產出
    PRIMARY KEY (machine, ts)
)
"""

INSERT_SQL = """
INSERT INTO oee_minute (machine, ts, state, produced, defects, ideal)
VALUES (%(machine)s, %(ts)s, %(state)s, %(produced)s, %(defects)s, %(ideal)s)
"""


def save(message: dict):
    rows = [{"machine": message["machine"], "ideal": message["ideal"], **m} for m in message["minutes"]]
    with psycopg.connect(DB_DSN, connect_timeout=3) as db:  # 刪舊寫新放在同一個交易
        db.execute("DELETE FROM oee_minute WHERE machine = %s", (message["machine"],))
        db.cursor().executemany(INSERT_SQL, rows)


def main():
    with psycopg.connect(DB_DSN, connect_timeout=3) as db:
        db.execute(CREATE_SQL)

    def on_connect(client, userdata, flags, rc, props):
        client.subscribe(TOPIC, qos=1)
        print(f"[oee] listening on {TOPIC}. Ctrl+C to stop.", flush=True)

    def on_message(client, userdata, msg):
        try:
            message = json.loads(msg.payload)
            save(message)
            print(f"[oee] saved {message['machine']}: {len(message['minutes'])} minutes", flush=True)
        except Exception as e:  # 一則壞訊息或 DB 暫時斷線不該讓程式停掉
            print(f"[oee] not saved: {e.__class__.__name__}: {e}", flush=True)

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="oee-subscriber")
    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(os.getenv("MQTT_HOST", "localhost"), int(os.getenv("MQTT_PORT", "1883")))
    try:
        client.loop_forever()
    except KeyboardInterrupt:
        client.disconnect()


if __name__ == "__main__":
    main()
