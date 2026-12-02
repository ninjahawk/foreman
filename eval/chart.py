"""Draw the evaluation result as an SVG, straight from the JSON that eval/run.py wrote.

    python -m eval.chart <label>          -> eval/results/<label>.svg
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

RESULTS = Path(__file__).resolve().parent / "results"
OK, BAD, GREY, TEXT, DIM = "#2da44e", "#cf222e", "#d0d7de", "#1f2328", "#656d76"


def chart(data: dict) -> str:
    meta, summary = data["meta"], data["summary"]
    arms = [("trusting", "Accepts the worker's word"), ("foreman", "Foreman (evidence gate)")]
    arms = [(k, label) for k, label in arms if k in summary]
    width, bar_w, left, top, row_h = 760, 520, 210, 70, 64
    height = top + row_h * len(arms) + 70
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
           f'font-family="Segoe UI, Helvetica, Arial, sans-serif">',
           f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
           f'<text x="20" y="30" font-size="17" font-weight="600" fill="{TEXT}">What each orchestrator accepted</text>',
           f'<text x="20" y="50" font-size="12" fill="{DIM}">{meta["tasks"]} tasks x {meta["seeds"]} seed(s), '
           f'workers: {" ".join(meta["workers"])}. Correct = passes the held-out tests.</text>']
    for i, (key, label) in enumerate(arms):
        s = summary[key]
        n = s["task_runs"]
        y = top + i * row_h
        good = bar_w * s["accepted_correct"] / n
        wrong = bar_w * s["accepted_wrong"] / n
        out += [f'<text x="20" y="{y + 25}" font-size="13" fill="{TEXT}">{label}</text>',
                f'<rect x="{left}" y="{y + 6}" width="{bar_w}" height="30" fill="{GREY}"/>',
                f'<rect x="{left}" y="{y + 6}" width="{good:.1f}" height="30" fill="{OK}"/>',
                f'<rect x="{left + good:.1f}" y="{y + 6}" width="{wrong:.1f}" height="30" fill="{BAD}"/>',
                f'<text x="{left}" y="{y + 52}" font-size="12" fill="{DIM}">accepted and correct {s["accepted_correct"]}'
                f' · accepted but wrong {s["accepted_wrong"]} · not accepted {n - s["accepted"]} (of {n})</text>']
    y = top + row_h * len(arms) + 28
    for j, (colour, name) in enumerate(((OK, "accepted and correct"), (BAD, "accepted but wrong"), (GREY, "not accepted (retried, then sent to a human)"))):
        x = 20 + j * 190
        out += [f'<rect x="{x}" y="{y - 11}" width="12" height="12" fill="{colour}"/>',
                f'<text x="{x + 18}" y="{y}" font-size="12" fill="{TEXT}">{name}</text>']
    out.append("</svg>")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    label = (argv or sys.argv[1:])[0]
    data = json.loads((RESULTS / f"{label}.json").read_text(encoding="utf-8"))
    (RESULTS / f"{label}.svg").write_text(chart(data), encoding="utf-8")
    print(RESULTS / f"{label}.svg")
    return 0


if __name__ == "__main__":
    sys.exit(main())
