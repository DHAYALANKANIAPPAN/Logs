#!/usr/bin/env python3
import argparse
import json
import time
import urllib.error
import urllib.request


def post_json(url: str, body: dict, timeout: float = 5.0) -> tuple[int, str]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "ignore")
    except Exception as exc:
        return 0, str(exc)


def get(url: str, timeout: float = 5.0) -> int:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status
    except Exception:
        return 0


def main():
    parser = argparse.ArgumentParser(description="Traffic generator for Payments & Inventory API")
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--mode", choices=["normal", "export-heavy", "bad-currency"], required=True)
    parser.add_argument("--duration", type=int, default=30)
    parser.add_argument("--rps", type=float, default=15.0)
    args = parser.parse_args()

    deadline = time.monotonic() + args.duration
    sent = 0
    errors = 0
    while time.monotonic() < deadline:
        if args.mode == "normal":
            status, _ = post_json(f"{args.url}/payments", {"amount": 25.0, "currency": "USD"})
            if status != 201:
                errors += 1
            get(f"{args.url}/inventory/SKU-100")
            sent += 1
            time.sleep(0.5)
        elif args.mode == "export-heavy":
            status, _ = post_json(f"{args.url}/reports/export", {"size_mb": 24, "label": f"batch-{sent}"}, timeout=5.0)
            sent += 1
            if status == 0:
                # Container likely died / OOM-killed
                break
            time.sleep(0.25)
        elif args.mode == "bad-currency":
            status, _ = post_json(f"{args.url}/payments", {"amount": 10.0, "currency": "XYZ"})
            sent += 1
            if status >= 500:
                errors += 1
            time.sleep(max(0.02, 1.0 / max(args.rps, 1.0)))

    print(json.dumps({"mode": args.mode, "sent": sent, "errors": errors}))


if __name__ == "__main__":
    main()
