"""Score the frozen labels, report API usage and generate the case-by-case table."""

import json
import math
from collections import Counter
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent
MODELS = ["decisions", "gemini", "deepseek", "luna"]


def read(name):
    return json.loads((ROOT / name).read_text())


def token_counts(row):
    u = row["usage"]
    if row["provider"] == "decisions":
        return u["total_input_tokens"], 0, u["total_output_tokens"]
    if row["provider"] == "gemini":
        cached = u.get("cachedContentTokenCount", 0)
        return (
            u["promptTokenCount"] - cached,
            cached,
            u.get("candidatesTokenCount", 0) + u.get("thoughtsTokenCount", 0),
        )
    return (
        u["prompt_cache_miss_tokens"],
        u["prompt_cache_hit_tokens"],
        u["completion_tokens"],
    )


def price(counts, rates):
    return sum(n * r for n, r in zip(counts, rates, strict=True)) / 1_000_000


def main():
    cases = read("cases.json")
    ids = {c["id"] for c in cases}
    assert len(ids) == len(cases) == 50
    rows = [
        json.loads(line) for line in (ROOT / "attempts.jsonl").read_text().splitlines()
    ]
    answers = {m: {} for m in MODELS}
    answers["luna"] = read("luna.json")
    bill = {}
    for name in MODELS[:-1]:
        subset = [r for r in rows if r["provider"] == name]
        used = [r for r in subset if "usage" in r]
        latencies = []
        for row in subset:
            if "answer" in row:
                assert row["id"] not in answers[name]
                answers[name][row["id"]] = row["answer"].strip()
                latencies.append(row["seconds"])
        rates = {
            "decisions": (0.10, 0, 0),
            "gemini": (0.30, 0.03, 2.50),
            "deepseek": (0.15, 0.003, 0.60),
        }[name]
        if name == "deepseek":
            assert all(
                int(r["utc"][11:13]) not in (1, 2, 3, 6, 7, 8, 9) for r in used
            ), "Recheck peak tariff"
        counts = [
            sum(parts) for parts in zip(*(token_counts(r) for r in used), strict=True)
        ]
        bill[name] = dict(
            attempts=len(subset),
            status_counts=dict(
                Counter(str(r.get("status", "network")) for r in subset)
            ),
            tokens=counts,
            usd=price(counts, rates),
            median_s=median(latencies),
            p95_s=sorted(latencies)[math.ceil(0.95 * len(latencies)) - 1],
        )
    usage = list(read("luna-usage.json").values())
    counts = [
        sum(u["input_tokens"] - u["cached_input_tokens"] for u in usage),
        sum(u["cached_input_tokens"] for u in usage),
        sum(u["output_tokens"] for u in usage),
    ]
    bill["luna"] = dict(
        batches=len(usage), tokens=counts, usd=price(counts, (0.10, 0.01, 0.50))
    )
    for name, values in answers.items():
        assert set(values) == ids, f"{name} incomplete: {ids - set(values)}"
        bill[name]["correct"] = sum(values[c["id"]] == c["expected"] for c in cases)
    output = []
    lines = [
        "# Ответы на 50 примерах",
        "",
        "| ID | Сообщение | Эталон | Decisions | Gemini | DeepSeek | Luna |",
        "|---|---|---|---|---|---|---|",
    ]
    for c in cases:
        preds = {name: answers[name][c["id"]] for name in MODELS}
        output.append(dict(id=c["id"], expected=c["expected"], answers=preds))
        message = c["message"].replace("|", "&#124;")
        context = " ".join(t["text"] for t in c["recent_turns"]).replace("|", "&#124;")
        if context:
            message = f"Бот: {context}<br>Ученик: {message}"
        cols = [c["id"], message, c["expected"]]
        for a in preds.values():
            cols.append(a if a == c["expected"] else f"**{a}**")
        lines.append("| " + " | ".join(cols) + " |")
    for filename, data in [("summary.json", bill), ("predictions.json", output)]:
        (ROOT / filename).write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        )
    (ROOT / "answers.md").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
