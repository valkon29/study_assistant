"""Run with PYTHONPATH=services/app and GEMINI_API_KEY in the environment."""

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import httpx
from study_assistant.decisions import (
    ROUTING_INSTRUCTIONS,
    action_criteria,
    choose,
)

ROOT = Path(__file__).resolve().parent


async def main():
    async with httpx.AsyncClient(
        headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]}, timeout=10
    ) as client:
        for suite in ("replay", "router"):
            for case in json.loads((ROOT / f"{suite}.json").read_text()):
                if sys.argv[1:] and case["id"] not in sys.argv[1:]:
                    continue
                if suite == "replay":
                    data, criteria = case["input"], case["choices"]
                    prompt = "Select the outcome requested by the task in the input."
                else:
                    status = case["goal_status"]
                    criteria = action_criteria(status is not None, status)
                    data = json.dumps(
                        dict(
                            message=case["message"],
                            has_goal=status is not None,
                            goal_status=status,
                            recent_turns=case["recent_turns"],
                        ),
                        ensure_ascii=False,
                    )
                    prompt = ROUTING_INSTRUCTIONS
                start = time.monotonic()
                result = await choose(client, data, criteria, prompt)
                answer = result.answers["action"]
                print(
                    json.dumps(
                        dict(
                            id=case["id"],
                            choice=answer.choice,
                            confidence=answer.confidence,
                            expected=case["expected"],
                            usage=result.usage,
                            seconds=round(time.monotonic() - start, 3),
                        )
                    ),
                    flush=True,
                )
                await asyncio.sleep(0.4)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
