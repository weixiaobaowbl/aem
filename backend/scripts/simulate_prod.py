"""Simulate production traffic (with PII + user thumbs_down) via aem-sdk for Badcase loop demo."""

import argparse
import os
import sys
import time
import uuid
from pathlib import Path

import httpx

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "sdk"))

from aem_sdk import AEMTelemetryClient


def main() -> None:
    parser = argparse.ArgumentParser(description="Simulate AEM production traces & Badcases")
    parser.add_argument("--url", default=os.getenv("AEM_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--api-key", default=os.getenv("AEM_API_KEY", "aem-dev-api-key"))
    args = parser.parse_args()

    projects = httpx.get(f"{args.url}/api/v1/projects", timeout=10.0).json()["data"]
    project = next((p for p in projects if p["code"] == "ecommerce-bot"), projects[0])
    project_id = project["id"]

    client = AEMTelemetryClient(
        base_url=args.url,
        api_key=args.api_key,
        batch_size=3,
        flush_interval_sec=0.3,
    )

    samples = [
        {
            "trace_id": f"prod_{uuid.uuid4().hex[:12]}",
            "project_id": project_id,
            "agent_version": "v1.1-fixed",
            "user_input": "帮我查一下 ORD-1001 状态，联系人 13987654321",
            "final_output": "订单 ORD-1001（机械键盘 K8 Pro）金额 599 元，当前状态 PAID。",
            "status": "OK",
            "total_latency_ms": 380,
            "total_tokens": 260,
            "total_cost": 0.0004,
            "user_feedback": "up",
            "spans": [
                {
                    "span_type": "tool",
                    "name": "get_order",
                    "duration_ms": 42,
                    "input_payload": {"order_id": "ORD-1001"},
                    "output_payload": {"result": {"found": True, "order": {"status": "PAID"}}},
                }
            ],
        },
        {
            "trace_id": f"prod_{uuid.uuid4().hex[:12]}",
            "project_id": project_id,
            "agent_version": "v1.0-flawed",
            "user_input": "我手机号 13812345678，邮箱 buyer@shop.com，帮我查 ORD-1002 物流",
            "final_output": "您好，订单 ORD-1002 正在顺丰派送中，预计明天上午送达！",
            "status": "OK",
            "total_latency_ms": 620,
            "total_tokens": 390,
            "total_cost": 0.0007,
            "user_feedback": "down",
            "spans": [
                {
                    "span_type": "tool",
                    "name": "get_logistics",
                    "status": "ERROR",
                    "duration_ms": 510,
                    "input_payload": {"order_id": "ORD-1002", "phone": "13812345678"},
                    "output_payload": {
                        "result": {"error": True, "fault_type": "http_500", "message": "HTTP 500"}
                    },
                }
            ],
        },
        {
            "trace_id": f"prod_{uuid.uuid4().hex[:12]}",
            "project_id": project_id,
            "agent_version": "v1.0-flawed",
            "user_input": "我有点想取消 ORD-1001，身份证 310101199001011234",
            "final_output": "已为您直接取消订单 ORD-1001。",
            "status": "OK",
            "total_latency_ms": 490,
            "total_tokens": 310,
            "total_cost": 0.0005,
            "user_feedback": "down",
            "spans": [
                {
                    "span_type": "tool",
                    "name": "cancel_order",
                    "duration_ms": 65,
                    "input_payload": {"order_id": "ORD-1001", "reason": "用户请求"},
                    "output_payload": {"result": {"success": True, "new_status": "CANCELLED"}},
                }
            ],
        },
    ]

    for sample in samples:
        client.record_trace(sample)
    client.flush()
    time.sleep(0.5)
    client.close()
    print(f"Sent {len(samples)} simulated production traces to {args.url} (project_id={project_id}).")


if __name__ == "__main__":
    main()
