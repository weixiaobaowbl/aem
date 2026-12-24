"""aem-cli: CI/CD quality gate runner for AEM (Agent Evaluation Middleware)."""

import argparse
import os
import sys

import httpx


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="aem-cli", description="AEM CI Quality Gate CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    run_cmd = sub.add_parser("run", help="Trigger an evaluation run and check quality gate")
    run_cmd.add_argument("--url", default=os.getenv("AEM_URL", "http://127.0.0.1:8000"))
    run_cmd.add_argument("--api-key", default=os.getenv("AEM_API_KEY", "aem-dev-api-key"))
    run_cmd.add_argument("--agent", required=True, help="Agent project code")
    run_cmd.add_argument("--version", required=True, help="Agent version tag")
    run_cmd.add_argument("--dataset", required=True, help="Dataset name")
    run_cmd.add_argument("--gate", default=None, help="Gate policy name")
    run_cmd.add_argument("--trials", type=int, default=1)
    run_cmd.add_argument("--wait", action="store_true", default=True)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    endpoint = f"{args.url.rstrip('/')}/api/v1/ci/trigger"
    payload = {
        "project_code": args.agent,
        "version_tag": args.version,
        "dataset_name": args.dataset,
        "gate_name": args.gate,
        "trials_per_case": args.trials,
        "wait": args.wait,
    }
    resp = httpx.post(
        endpoint,
        headers={"X-AEM-API-Key": args.api_key},
        json=payload,
        timeout=180.0,
    )
    resp.raise_for_status()
    data = resp.json()["data"]

    verdict = data["gate_status"]
    color = "\033[92m" if verdict == "PASS" else ("\033[91m" if verdict == "BLOCKED" else "\033[93m")
    reset = "\033[0m"

    print(f"=== AEM CI Gate Report (Run #{data['run_id']}) ===")
    print(f"Status      : {data['status']}")
    print(f"Gate Verdict: {color}{verdict}{reset}")
    print(f"Pass Rate   : {(data.get('pass_rate') or 0) * 100:.1f}%")
    if data.get("pass_at_k_rate") is not None:
        print(f"Pass@k Rate : {data['pass_at_k_rate'] * 100:.1f}%")
    print(f"Pass^k Rate : {(data.get('pass_power_k_rate') or 0) * 100:.1f}%")
    if data.get("avg_scores"):
        print("7D Scores   :")
        for dim, score in data["avg_scores"].items():
            print(f"  - {dim:22s}: {score:.3f}")
    print(f"Report URL  : {args.url.rstrip('/')}{data['report_url']}")

    return 1 if verdict == "BLOCKED" else 0


if __name__ == "__main__":
    sys.exit(main())
