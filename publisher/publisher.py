"""
設備模擬器：定期送出假的馬達 telemetry 到 MQTT。

Topic:   factory/{line_id}/{device_id}/telemetry
Payload: {"device_id", "line_id", "seq", "ts", "current_a", "rpm", "temperature_c", "status"}

設定（環境變數或專案根目錄的 .env）：
  MQTT_HOST, MQTT_PORT, LINE_ID, DEVICE_COUNT, PUBLISH_INTERVAL_SEC, ANOMALY_RATE, MQTT_QOS
"""
import json
import math
import os
import random
import signal
import time
from datetime import datetime, timezone
from pathlib import Path

import paho.mqtt.client as mqtt
from dotenv import load_dotenv

# 不管從哪個資料夾執行，都讀專案根目錄的 .env（相對於本檔案位置）
PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

MQTT_HOST = os.getenv("MQTT_HOST", "localhost")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
LINE_ID = os.getenv("LINE_ID", "line1")
DEVICE_COUNT = int(os.getenv("DEVICE_COUNT", "2"))
INTERVAL = float(os.getenv("PUBLISH_INTERVAL_SEC", "1.0"))
ANOMALY_RATE = float(os.getenv("ANOMALY_RATE", "0.03"))
QOS = int(os.getenv("MQTT_QOS", "1"))

running = True

# seq = 啟動時間（秒）× 1,000,000 + 本次第幾筆。
# 重開後不會跟舊資料撞號；seq // 1_000_000 相同代表同一次執行。
SEQ_BASE = int(time.time()) * 1_000_000


def stop(*_):
    global running
    running = False


signal.signal(signal.SIGINT, stop)
signal.signal(signal.SIGTERM, stop)


class MotorSimulator:
    """一台馬達：正常時電流隨負載緩慢起伏，異常時電流尖峰、轉速下降、溫度上升。"""

    def __init__(self, device_id: str):
        self.device_id = device_id
        self.seq = SEQ_BASE
        self.phase = random.uniform(0, 2 * math.pi)
        self.base_current = random.uniform(4.5, 5.5)
        self.base_rpm = random.uniform(1450, 1500)
        self.temperature = random.uniform(38, 42)

    def next_reading(self) -> dict:
        self.seq += 1
        t = time.time()
        is_anomaly = random.random() < ANOMALY_RATE

        load = 0.5 * math.sin(t / 30 + self.phase)  # 約 3 分鐘一個負載週期
        current = self.base_current + load + random.gauss(0, 0.08)
        rpm = self.base_rpm - 20 * load + random.gauss(0, 3)
        self.temperature += (40 + 2 * load - self.temperature) * 0.05 + random.gauss(0, 0.05)
        temperature = self.temperature

        if is_anomaly:
            current *= random.uniform(1.6, 2.2)
            rpm *= random.uniform(0.80, 0.92)
            temperature += random.uniform(5, 12)

        return {
            "device_id": self.device_id,
            "line_id": LINE_ID,
            "seq": self.seq,
            "ts": datetime.now(timezone.utc).isoformat(),
            "current_a": round(current, 3),
            "rpm": round(rpm, 1),
            "temperature_c": round(temperature, 2),
            "status": "anomaly" if is_anomaly else "normal",
        }


def main():
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"publisher-{LINE_ID}",
    )
    client.on_connect = lambda c, u, f, rc, p: print(f"[publisher] connected to {MQTT_HOST}:{MQTT_PORT} rc={rc}")
    client.on_disconnect = lambda c, u, f, rc, p: print(f"[publisher] disconnected rc={rc}")
    client.reconnect_delay_set(min_delay=1, max_delay=10)

    client.connect(MQTT_HOST, MQTT_PORT, keepalive=30)
    client.loop_start()

    motors = [MotorSimulator(f"motor{i:02d}") for i in range(1, DEVICE_COUNT + 1)]
    print(f"[publisher] {len(motors)} devices, every {INTERVAL}s, QoS {QOS}. Ctrl+C to stop.")

    sent = 0
    try:
        while running:
            start = time.monotonic()
            for m in motors:
                msg = m.next_reading()
                topic = f"factory/{LINE_ID}/{m.device_id}/telemetry"
                client.publish(topic, json.dumps(msg), qos=QOS)
                sent += 1
                if msg["status"] == "anomaly":
                    print(f"[publisher] ⚠ anomaly injected: {m.device_id} seq={msg['seq']}")
            if sent % (len(motors) * 10) == 0:
                print(f"[publisher] sent {sent} messages")
            time.sleep(max(0.0, INTERVAL - (time.monotonic() - start)))
    finally:
        client.loop_stop()
        client.disconnect()
        print(f"[publisher] stopped. total sent = {sent}")


if __name__ == "__main__":
    main()
