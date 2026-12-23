"""給 LLM 看的資料說明。只描述白名單 view（見 sql_guard.ALLOWED_RELATIONS）。
tests 會驗證這裡寫的每個欄位真的存在於 view，避免文件與 schema 脫節。"""

# view 名稱 → 欄位 → 說明
VIEWS: dict[str, dict[str, str]] = {
    "v_fab_wip": {
        "lot_id": "lot 編號",
        "product": "產品（A100 / B200 / C300）",
        "priority": "1 = hot lot，0 = 一般",
        "step_name": "目前所在站：CLEAN / LITHO / ETCH / DEP / INSPECT",
        "tool_id": "正在處理的機台；排隊中為 NULL",
        "lot_state": "QUEUE = 排隊中，RUN = 處理中",
        "arrive_ts": "到達此站的時間",
        "track_in_ts": "上機時間；排隊中為 NULL",
        "due_ts": "交期",
        "hold_reason": "被 hold 的原因；沒被 hold 為 NULL",
    },
    "v_fab_wip_by_step": {
        "step_name": "站名",
        "queued": "該站排隊中的 lot 數",
        "running": "該站處理中的 lot 數",
    },
    "v_fab_lot_cycle": {
        "lot_id": "已完工 lot 編號（只含已完工）",
        "product": "產品",
        "priority": "1 = hot lot",
        "release_ts": "投料時間",
        "finish_ts": "完工時間",
        "due_ts": "交期",
        "cycle_hours": "cycle time（小時）= process_hours + queue_hours",
        "process_hours": "純處理時間（小時）",
        "queue_hours": "排隊時間（小時）",
        "is_late": "是否逾期（布林）",
    },
    "v_fab_step_stats": {
        "step_name": "站名",
        "step_seq": "該站在製程路徑第一次出現的順序（LITHO 是重入站，路徑上出現兩次，兩次合併統計）",
        "lots": "已走完該站的次數（重入站如 LITHO 每次造訪算一次，所以會是 lot 數的兩倍）",
        "avg_queue_min": "平均排隊時間（分鐘）",
        "avg_process_min": "平均處理時間（分鐘）",
    },
    "v_fab_tool_util": {
        "tool_id": "機台編號，例如 LITHO-01",
        "station": "所屬站",
        "prd_hours": "生產時數",
        "sby_hours": "待機時數",
        "udt_hours": "非預期故障時數",
        "sdt_hours": "預定保養時數",
        "availability": "(生產+待機)/總時間，0..1",
        "utilization": "生產/總時間，0..1",
    },
}


def render() -> str:
    lines = []
    for view, cols in VIEWS.items():
        lines.append(f"{view}")
        lines.extend(f"  - {c}: {d}" for c, d in cols.items())
    return "\n".join(lines)
