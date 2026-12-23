"""
訂閱 factory/+/+/telemetry，寫進 PostgreSQL 的 telemetry 表。

刻意保持簡單：一則訊息一次 INSERT。之後（v3）可以改成批次寫入並比較效能。

設定（環境變數或專案根目錄的 .env）：
  MQTT_HOST, MQTT_PORT, MQTT_QOS, SUBSCRIBER_CLEAN_SESSION,
  POSTGRES_HOST, POSTGRES_PORT, POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB
"""
import json
import os
import signal
import time
from pathlib import Path

import paho.mqtt.client as mqtt
import psycopg
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

MQTT_HOST = os.getenv("MQTT_HOST", "localhost")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
QOS = int(os.getenv("MQTT_QOS", "1"))
# false = persistent session：subscriber 離線期間的 QoS1 訊息由 broker 暫存，重連後補送
CLEAN_SESSION = os.getenv("SUBSCRIBER_CLEAN_SESSION", "true").lower() == "true"
TOPIC = "factory/+/+/telemetry"

DB_DSN = (
    f"host={os.getenv('POSTGRES_HOST', 'localhost')} "
    f"port={os.getenv('POSTGRES_PORT', '5432')} "
    f"user={os.getenv('POSTGRES_USER', 'factory')} "
    f"password={os.getenv('POSTGRES_PASSWORD', 'factory_dev')} "
    f"dbname={os.getenv('POSTGRES_DB', 'factory')}"
)

INSERT_SQL = """
INSERT INTO telemetry (device_id, line_id, seq, ts, current_a, rpm, temperature_c, status)
VALUES (%(device_id)s, %(line_id)s, %(seq)s, %(ts)s, %(current_a)s, %(rpm)s, %(temperature_c)s, %(status)s)
ON CONFLICT (device_id, seq) DO NOTHING
"""

REQUIRED = {"device_id", "line_id", "seq", "ts"}

stats = {"received": 0, "inserted": 0, "duplicate": 0, "bad": 0}
running = True


def stop(*_):
    global running
    running = False


signal.signal(signal.SIGINT, stop)
signal.signal(signal.SIGTERM, stop)


def connect_db() -> psycopg.Connection | None:
    """一直重試到連上為止；等待中被要求停止則回傳 None。"""
    while running:
        try:
            conn = psycopg.connect(DB_DSN, autocommit=True, connect_timeout=3)
            print("[subscriber] connected to PostgreSQL")
            return conn
        except psycopg.OperationalError as e:
            print(f"[subscriber] DB not ready ({e.__class__.__name__}), retry in 3s")
            time.sleep(3)
    return None


def main():
    db = connect_db()
    if db is None:
        return

    def on_connect(client, userdata, flags, rc, props):
        print(f"[subscriber] connected to MQTT rc={rc} session_present={flags.session_present}")
        client.subscribe(TOPIC, qos=QOS)  # 重連時重新訂閱

    def on_message(client, userdata, msg):
        nonlocal db
        stats["received"] += 1
        try:
            data = json.loads(msg.payload)
            if not REQUIRED.issubset(data):
                raise ValueError(f"missing fields: {REQUIRED - set(data)}")
        except (json.JSONDecodeError, ValueError) as e:
            stats["bad"] += 1
            print(f"[subscriber] bad message on {msg.topic}: {e}")
            return

        for col in ("current_a", "rpm", "temperature_c", "status"):
            data.setdefault(col, None)

        # 寫入成功才往下走：DB 斷線時重連後重寫同一筆。
        # 就算上次其實已寫入，ON CONFLICT 也會擋掉重複。
        while True:
            try:
                cur = db.execute(INSERT_SQL, data)
                break
            except psycopg.OperationalError:
                print("[subscriber] lost DB connection, reconnecting...")
                time.sleep(1)
                new_db = connect_db()
                if new_db is None:
                    print(f"[subscriber] stopping, not saved: {data['device_id']} seq={data['seq']}")
                    return
                db = new_db

        if cur.rowcount == 1:
            stats["inserted"] += 1
        else:
            stats["duplicate"] += 1

        if stats["received"] % 50 == 0:
            print(f"[subscriber] {stats}")

    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id="subscriber-db",
        clean_session=CLEAN_SESSION,
    )
    client.on_connect = on_connect
    client.on_message = on_message
    client.reconnect_delay_set(min_delay=1, max_delay=10)

    client.connect(MQTT_HOST, MQTT_PORT, keepalive=30)
    client.loop_start()
    print(f"[subscriber] listening on {TOPIC} (QoS {QOS}, clean_session={CLEAN_SESSION}). Ctrl+C to stop.")

    try:
        while running:
            time.sleep(0.5)
    finally:
        client.loop_stop()
        client.disconnect()
        db.close()
        print(f"[subscriber] stopped. {stats}")


if __name__ == "__main__":
    main()
