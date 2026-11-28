"""Freeze end-to-end questions before calling the provider; never send expected facts."""

import json
from pathlib import Path

from videoatlas.files import atomic_json

root = Path(__file__).resolve().parents[2]
directory = root / "项目八股/审查/2026-11-20"
old = json.loads((directory / "独立来源验收问题.json").read_text(encoding="utf-8-sig"))
cases = [c for c in old["cases"] if c["id"] in {"C09", "C10", "K09", "K10", "C01", "K01"}]
cases += [
    {
        "id": "T-C09",
        "source": "captions",
        "category": "timed_visual",
        "question": "请查看00:20的原始画面：观看者耳朵上佩戴了什么辅助设备？",
        "facts": ["助听器"],
    },
    {
        "id": "T-C10",
        "source": "captions",
        "category": "timed_visual",
        "question": "请查看00:36的原始画面：这里是什么场所？",
        "facts": ["图书馆"],
    },
    {
        "id": "T-K09",
        "source": "keyboard",
        "category": "timed_visual",
        "question": "请查看00:16的原始画面，分别描述女性左臂与右手的状态，不要把一只手的动作说成双手。",
        "facts": ["左臂吊带", "右手操作键盘"],
    },
    {
        "id": "T-K10",
        "source": "keyboard",
        "category": "timed_visual",
        "question": "请查看00:20的原始画面：这位演示者用什么敲击键盘？",
        "facts": ["口含辅助棒"],
    },
    {
        "id": "N-C09",
        "source": "captions",
        "category": "negative_frame",
        "question": "仅查看00:14这一帧：能确认第一位观看者耳部佩戴什么辅助设备吗？看不清请明确说不能确认，不推断别的时间。",
        "facts": ["该帧不能确认耳部设备"],
    },
    {
        "id": "N-K09",
        "source": "keyboard",
        "category": "negative_frame",
        "question": "仅查看00:12这一帧：能确认女性手臂的状态吗？该帧没有女性请说明，不能拿其他时间来回答。",
        "facts": ["该帧没有女性，不能确认"],
    },
]
target = directory / "第九轮/正式视觉验收问题.json"
if target.exists():
    raise ValueError("Preserve existing preregistered questions")
atomic_json(
    target,
    {
        "source_hashes": old["source_hashes"],
        "scope": "Full production ASK path; original four questions remain unchanged; timed positives and negatives are distinct diagnostics; facts never sent to the model",
        "cases": cases,
    },
)
