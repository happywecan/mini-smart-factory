"""
把模型算好的硬碟風險分數（drive_scores.csv）按週重播到 MQTT，模擬「每週收到新分數」。

用法：python drives/replay.py [csv 路徑] [--interval 每週間隔秒數]
"""
import argparse
import csv
import json
import os
import time
from itertools import groupby
from pathlib import Path

import paho.mqtt.client as mqtt
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

TOPIC = "factory/drives/risk"  # 一週一則訊息


def to_drive(row):
    number = lambda v: float(v) if v else None
    return {
        "serial_number": row["serial_number"],
        "score": float(row["score"]),
        "smart_5": number(row["smart_5_raw"]),
        "smart_187": number(row["smart_187_raw"]),
        "smart_197": number(row["smart_197_raw"]),
        "smart_198": number(row["smart_198_raw"]),
        "fail_date": row["fail_date"][:10] or None,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("csv", nargs="?", default=str(PROJECT_ROOT / "drives" / "drive_scores.csv"))
    parser.add_argument("--interval", type=float, default=5)
    args = parser.parse_args()

    with open(args.csv, newline="", encoding="utf-8") as f:
        rows = sorted(csv.DictReader(f), key=lambda r: r["date"])

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="drive-replay")
    client.connect(os.getenv("MQTT_HOST", "localhost"), int(os.getenv("MQTT_PORT", "1883")))
    client.loop_start()
    try:
        for week, group in groupby(rows, key=lambda r: r["date"][:10]):
            group = list(group)
            payload = {
                "week": week,
                "model": group[0]["model"],
                "examples": int(group[0]["examples"]),
                "drives": [to_drive(r) for r in group],
            }
            client.publish(TOPIC, json.dumps(payload), qos=1).wait_for_publish(10)
            print(f"[replay] {week}: {len(group)} drives", flush=True)
            time.sleep(args.interval)
    finally:
        client.loop_stop()
        client.disconnect()


if __name__ == "__main__":
    main()
