"""Read label-free inputs on stdin and emit individual API attempts as JSONL."""

import asyncio
import json
import os
import sys
import time
from datetime import UTC, datetime

import httpx

MODELS = {
    "decisions": "gemini-decision-1",
    "gemini": "gemini-3.5-flash-lite",
    "deepseek": "deepseek-flash",
}
GOOGLE = "https://generativelanguage.googleapis.com/v1beta"
OUTPUT_LIMIT = 384


def make_request(provider, system, case):
    model = MODELS[provider]
    data = json.dumps(case["input"], ensure_ascii=False)
    criteria = case["criteria"]
    if provider == "decisions":
        return f"{GOOGLE}/decisions", {
            "model": model,
            "input": data,
            "questions": {
                "action": {
                    "type": "choice",
                    "instructions": system,
                    "criteria": criteria,
                }
            },
        }
    instruction = system + "\nReturn exactly one allowed action key. No explanation."
    prompt = json.dumps(
        {"criteria": criteria, "input": case["input"]}, ensure_ascii=False
    )
    if provider == "gemini":
        return f"{GOOGLE}/models/{model}:generateContent", {
            "systemInstruction": {"parts": [{"text": instruction}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0, "maxOutputTokens": OUTPUT_LIMIT},
        }
    return "https://api.deepseek.com/chat/completions", {
        "model": model,
        "temperature": 0,
        "max_tokens": OUTPUT_LIMIT,
        "messages": [
            {"role": "system", "content": instruction},
            {"role": "user", "content": prompt},
        ],
    }


def unpack(provider, body):
    if provider == "decisions":
        answer = body["answers"]["action"]
        return dict(
            answer=answer["choice"],
            confidence=answer["confidence"],
            usage=body["usage"],
        )
    if provider == "gemini":
        candidate = body["candidates"][0]
        answer = "".join(
            p.get("text", "")
            for p in candidate.get("content", {}).get("parts", [])
            if not p.get("thought")
        )
        return dict(
            answer=answer, usage=body["usageMetadata"], finish=candidate["finishReason"]
        )
    candidate = body["choices"][0]
    return dict(
        answer=candidate["message"].get("content") or "",
        usage=body["usage"],
        finish=candidate["finish_reason"],
    )


async def run(provider, payload):
    if provider == "deepseek":
        headers = {"Authorization": "Bearer " + os.environ["DEEPSEEK_API_KEY"]}
    else:
        headers = {"x-goog-api-key": os.environ["GEMINI_API_KEY"]}
    async with httpx.AsyncClient(timeout=45, headers=headers) as client:
        for case in payload["cases"]:
            url, request = make_request(provider, payload["system"], case)
            for attempt in range(1, 4):
                start = time.monotonic()
                row = dict(
                    id=case["id"],
                    provider=provider,
                    model=MODELS[provider],
                    attempt=attempt,
                    utc=datetime.now(UTC).isoformat(),
                )
                try:
                    response = await client.post(url, json=request)
                    row["status"] = response.status_code
                    if response.is_success:
                        row.update(unpack(provider, response.json()))
                    else:
                        row["error"] = response.reason_phrase
                        row["daily_limit"] = (
                            "perday" in response.text.lower()
                            or "per day" in response.text.lower()
                        )
                except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
                    row["error"] = type(exc).__name__
                row["seconds"] = round(time.monotonic() - start, 3)
                print(json.dumps(row, ensure_ascii=False), flush=True)
                if row.get("daily_limit"):
                    return
                if "answer" in row or row.get("status", 503) not in {
                    429,
                    500,
                    502,
                    503,
                    504,
                }:
                    break
                if attempt < 3:
                    await asyncio.sleep(10 * attempt)
            await asyncio.sleep(
                {"gemini": 4.2, "decisions": 0.4, "deepseek": 0.4}[provider]
            )


async def main():
    payload = json.load(sys.stdin)
    # Bound all three attempts at peak prices and with no cache hits.
    cost_limit = (
        sum(
            (
                len(
                    json.dumps(
                        make_request("deepseek", payload["system"], c)[1],
                        ensure_ascii=False,
                    ).encode()
                )
                + 512
            )
            * 0.30
            + OUTPUT_LIMIT * 1.20
            for c in payload["cases"]
        )
        * 3
        / 1_000_000
    )
    assert cost_limit < 0.5
    await asyncio.gather(*(run(provider, payload) for provider in MODELS))


if __name__ == "__main__":
    asyncio.run(main())
