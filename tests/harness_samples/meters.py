#!/usr/bin/env python3
"""Read-only CLI meter stand-ins for the gateway integration test."""

import json
import sys
from pathlib import Path

exe = Path(__file__)


def count():
    with exe.with_suffix(".reads").open("a") as log:
        log.write("x")
    return (exe.parent / "fail").exists()


if sys.argv[1] == "--version":
    print(exe.name, "0.6.0")
elif sys.argv[1] == "login":
    print("ok")
elif sys.argv[1] == "models":
    print("gemini\tGemini")
elif sys.argv[1] == "usage":
    if count():
        sys.exit("private")
    print("Gemini Models\tWeekly Limit Remaining\t91%\t2026-12-20T05:36:03Z")
    print("Claude and GPT models\tFive Hour Limit Remaining\t100%\t")
else:
    assert sys.argv[1] == "app-server"
    for line in sys.stdin:
        message = json.loads(line)
        method = message["method"]
        if method == "initialize":
            result = {}
        elif method == "initialized":
            ready = True
            continue
        elif method == "model/list":
            result = {"data": [{"id": "test", "isDefault": True}]}
        else:
            assert ready and method == "account/rateLimits/read"
            if count():
                print(json.dumps({"id": message["id"], "error": {"message": "private"}}), flush=True)
                continue
            result = {"rateLimits": {
                "primary": {"usedPercent": 20, "windowDurationMins": 300, "resetsAt": 60},
                "secondary": {"usedPercent": 75, "windowDurationMins": 10080},
                "credits": {"hasCredits": True, "unlimited": False, "balance": "5"}},
                "rateLimitResetCredits": {"availableCount": 2, "credits": [{"id": "private"}]}}
        print(json.dumps({"id": message["id"], "result": result}), flush=True)
