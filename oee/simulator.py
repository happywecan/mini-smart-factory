"""
模擬三台機器過去 8 小時的生產紀錄（每分鐘一筆），送到 MQTT。

三台各有一種毛病，方便在看板上分辨 OEE 的三個部分：
  1號機：常故障       → 稼動率低
  2號機：跑得慢       → 表現率低
  3號機：不良品多     → 良率低

用法：python oee/simulator.py   （先啟動 python oee/subscriber.py）
"""
import json
import os
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

import paho.mqtt.client as mqtt
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

TOPIC = "factory/oee/minutes"
SHIFT_MINUTES = 480
IDEAL_PER_MINUTE = 10  # 機器全速時每分鐘應該做幾個

MACHINES = {
    #          每分鐘發生故障的機率, 實際速度（相對全速）, 不良率
    "1號機": {"breakdown": 0.015, "speed": 0.95, "defect": 0.01},
    "2號機": {"breakdown": 0.001, "speed": 0.68, "defect": 0.01},
    "3號機": {"breakdown": 0.001, "speed": 0.95, "defect": 0.12},
}


def simulate(machine: str, start: datetime, rng: random.Random) -> list[dict]:
    profile = MACHINES[machine]
    minutes, state, left = [], "生產中", 0
    for i in range(SHIFT_MINUTES):
        if left == 0:
            roll = rng.random()
            if roll < profile["breakdown"]:
                state, left = "故障", rng.randint(10, 30)
            elif roll < profile["breakdown"] + 0.004:
                state, left = "缺料", rng.randint(5, 10)
            else:
                state = "生產中"
        if i in range(240, 260):  # 每台每班換線一次，20 分鐘
            state, left = "換線", 260 - i
        produced = defects = 0
        if state == "生產中":
            produced = max(0, round(IDEAL_PER_MINUTE * rng.gauss(profile["speed"], 0.04)))
            produced = min(produced, IDEAL_PER_MINUTE)
            defects = sum(rng.random() < profile["defect"] for _ in range(produced))
        minutes.append({
            "ts": (start + timedelta(minutes=i)).isoformat(),
            "state": state,
            "produced": produced,
            "defects": defects,
        })
        left = max(0, left - 1)
    return minutes


def main():
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    start = now - timedelta(minutes=SHIFT_MINUTES)
    rng = random.Random(7)  # 固定種子：每次跑出一樣的故事

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="oee-simulator")
    client.connect(os.getenv("MQTT_HOST", "localhost"), int(os.getenv("MQTT_PORT", "1883")))
    client.loop_start()
    try:
        for machine in MACHINES:
            minutes = simulate(machine, start, rng)
            payload = {"machine": machine, "ideal": IDEAL_PER_MINUTE, "minutes": minutes}
            client.publish(TOPIC, json.dumps(payload), qos=1).wait_for_publish(10)
            running = sum(m["state"] == "生產中" for m in minutes)
            produced = sum(m["produced"] for m in minutes)
            good = produced - sum(m["defects"] for m in minutes)
            oee = good / (SHIFT_MINUTES * IDEAL_PER_MINUTE)
            print(f"[oee] {machine}: 生產 {running} 分鐘, 產出 {produced}, 良品 {good}, OEE {oee:.1%}")
    finally:
        client.loop_stop()
        client.disconnect()


if __name__ == "__main__":
    main()
