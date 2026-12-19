#!/usr/bin/env python3
"""OpenCode CLI stand-in. Record only temporary test credentials in the fixture's private folder."""

import json
import os
import sys
from pathlib import Path


def emit(**data):
    print(json.dumps({"jsonrpc": "2.0", **data}), flush=True)


def update(kind, **fields):
    emit(method="session/update", params={"sessionId": sid, "update": {"sessionUpdate": kind, **fields}})


def finish(text):
    for chunk in ["answer ", text]:
        update("agent_message_chunk", content={"type": "text", "text": chunk})
    for amount in (1, 2):
        update("usage_update", used=4, size=100, cost={"amount": amount, "currency": "USD"})
    emit(id=turn, result={"stopReason": "end_turn", "usage": {"inputTokens": 1, "outputTokens": 2,
                                                              "totalTokens": 4, "cachedReadTokens": 1}})


def select(key, values):
    return {"id": key, "type": "select", "name": key, "currentValue": values[0],
            "options": [{"name": value, "value": value} for value in values]}


args = sys.argv[1:]
if args == ["upgrade", "--method", "curl"]:
    print("already current")
    sys.exit(0)
assert os.environ["OPENCODE_DISABLE_AUTOUPDATE"] == "1"
models = ["opencode/free", "test/variants"]
if args == ["--version"]:
    print("opencode v" + os.getenv("TEST_CLI_VERSION", "2.6.4"))
elif args == ["models", "--standalone"]:
    print(*models, sep="\n")
elif args == ["auth", "list", "--format", "json", "--standalone"]:
    print(os.getenv("TEST_AUTH", "[]"))
elif args == ["acp"]:
    sid = "ses_test"
    assert os.getpid() == os.getpgrp()
    for line in sys.stdin:
        message = json.loads(line)
        with Path(__file__).with_suffix(".jsonl").open("a") as log:
            print(line.strip(), file=log)
        method = message.get("method")
        rid = message.get("id")
        params = message.get("params", {})
        if method == "initialize":
            assert params["protocolVersion"] == 1
            emit(id=rid, result={"protocolVersion": 1, "agentInfo": {"name": "OpenCode",
                                 "version": os.getenv("TEST_AGENT_VERSION", "2.6.4")},
                                 "agentCapabilities": {"sessionCapabilities": {"resume": {}, "delete": {}},
                                                       "mcpCapabilities": {"http": True}},
                                 "_meta": {"steering": {"supported": not os.getenv("NO_STEER")}}})
        elif method in ("session/new", "session/resume"):
            assert params["cwd"] == os.getcwd()
            assert json.loads(os.environ["OPENCODE_CONFIG_CONTENT"])["policies"][-1]["effect"] == "allow"
            options = [select("model", models), select("mode", ["build", "plan"])]
            if method == "session/resume":
                assert params["sessionId"] == sid
                emit(id=rid, result={"configOptions": options})
            else:
                emit(id=rid, result={"sessionId": sid, "configOptions": options})
        elif method == "session/set_config_option":
            assert params["sessionId"] == sid
            if params["configId"] == "model":
                assert params["value"] in models
                if params["value"] == models[1]:
                    options.append(select("effort", ["default", "high"]))
            else:
                assert params["configId"] == "effort" and params["value"] == "high"
            emit(id=rid, result={"configOptions": options})
        elif method == "session/prompt":
            turn = rid
            text = params["prompt"][0]["text"]
            if text.endswith("permission"):
                emit(method="session/request_permission", id=101,
                     params={"sessionId": sid, "toolCall": {"toolCallId": "t", "kind": "execute", "title": "ls"},
                             "options": [{"optionId": key, "name": key, "kind": kind} for key, kind in
                                         [("always", "allow_always"), ("once", "allow_once"), ("reject", "reject_once")]]})
            elif text.endswith("wait") or text.startswith("sleep 30"):
                update("agent_message_chunk", content={"type": "text", "text": "waiting "})
            else:
                finish(text.split("\n\n---\n\n")[-1])
        elif method is None and rid == 101:
            finish(message["result"]["outcome"]["optionId"])
        elif method == "_session/steering":
            assert params["sessionId"] == sid
            emit(id=rid, result={"status": "injected"})
            finish(params["prompt"][0]["text"])
        elif method == "session/cancel":
            assert params["sessionId"] == sid and rid is None
            emit(id=turn, result={"stopReason": "cancelled"})
        elif method == "session/delete":
            assert params["sessionId"] == sid
            emit(id=rid, result={})
        else:
            raise AssertionError(message)
else:
    raise AssertionError(args)
