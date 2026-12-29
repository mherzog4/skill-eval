"""A synthetic adapter fixture, not a model or a skill interpreter."""

import argparse
import json
import sys

from .core import parse_json


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("before", "after"), default="after")
    args = parser.parse_args()
    request = parse_json(sys.stdin.buffer.read(4 * 1024 * 1024))
    case = request["case"]
    item = case["input"]
    steps: list[dict] = [{"kind": "assistant", "content": "I will use the supplied synthetic input."}]
    if item["task"] == "receipt":
        output = json.dumps({"status": "ready" if args.mode == "after" else "pending", "item": item["item"]})
    elif item["task"] == "lookup":
        tool_result = {"stock": 4}
        steps.append({"kind": "tool", "tool": "inventory", "arguments": {"item": item["item"]}, "result": tool_result})
        output = "4 units are available." if args.mode == "after" else "40 units are available."
    else:
        output = "Please supply the missing item name."
    print(json.dumps({"case_id": case["id"], "status": "ok", "output": output,
                      "steps": steps, "metadata": {"runner": "synthetic-fixture-v1", "model": "none"}}))


if __name__ == "__main__":
    main()
