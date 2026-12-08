"""Build a label-free packet with the production router instructions."""

import json
from pathlib import Path

from study_assistant.decisions import ROUTING_INSTRUCTIONS, action_criteria


def build(cases):
    rows = []
    for case in cases:
        status = case["goal_status"]
        data = {
            "message": case["message"],
            "has_goal": status is not None,
            "goal_status": status,
            "recent_turns": case["recent_turns"],
        }
        criteria = action_criteria(status is not None, status)
        if case["expected"] not in criteria:
            raise ValueError(f"Invalid reference for {case['id']}")
        rows.append({"id": case["id"], "input": data, "criteria": criteria})
    return {"system": ROUTING_INSTRUCTIONS, "cases": rows}


if __name__ == "__main__":
    cases = json.loads(Path(__file__).with_name("cases.json").read_text())
    print(json.dumps(build(cases), ensure_ascii=False))
