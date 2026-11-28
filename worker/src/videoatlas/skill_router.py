"""Trusted capability packages drive phases, exposed tools and output contracts."""

import json
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

TOOL_NAMES = frozenset({"search_evidence", "read_evidence", "list_sections", "read_recent_messages", "read_video_frames"})
PHASE_NAMES = frozenset({"map_all_sources", "retrieve", "answer", "verify"})


@dataclass(frozen=True)
class Skill:
    id: str
    modes: tuple[str, ...]
    steps: tuple[str, ...]
    tools: tuple[str, ...]
    questions: str
    instructions: str

    def validate(self, result):
        count = len(result.get("questions", []))
        if self.questions == "two_to_four" and not 2 <= count <= 4:
            raise ValueError("Quiz output requires 2 to 4 self-test questions with answers")
        if self.questions == "empty" and count:
            raise ValueError("This task does not request self-test questions; use questions=[]")
        return result


@lru_cache(maxsize=1)
def catalog():
    result = []
    modes = set()
    identities = set()
    for path in sorted((Path(__file__).parent / "skills").glob("*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        skill = Skill(
            raw["id"],
            tuple(raw["modes"]),
            tuple(raw["steps"]),
            tuple(raw["tools"]),
            raw["questions"],
            raw["instructions"],
        )
        if (
            skill.id in identities
            or modes.intersection(skill.modes)
            or not set(skill.tools) <= TOOL_NAMES
            or not set(skill.steps) <= PHASE_NAMES
            or not skill.tools
        ):
            raise ValueError("Invalid or overlapping capability package")
        if skill.questions not in {"empty", "two_to_four"}:
            raise ValueError("Unknown capability output contract")
        identities.add(skill.id)
        modes.update(skill.modes)
        result.append(skill)
    if modes != {"ASK", "GRADE", "NOTES", "OUTLINE", "QUIZ", "REVIEW"}:
        raise ValueError("Capability catalog does not cover the application task modes")
    return tuple(result)


def route(mode="ASK", has_history=False):
    for skill in catalog():
        if mode in skill.modes:
            tools = (
                skill.tools
                if has_history
                else tuple(name for name in skill.tools if name != "read_recent_messages")
            )
            return replace(skill, tools=tools)
    raise ValueError("Unknown learning task mode")


def instructions(skill, policy="routed"):
    if policy == "routed":
        return f"当前能力：{skill.id}\n" + skill.instructions
    if policy != "all":
        raise ValueError("Unknown capability context policy")
    return "只执行当前任务对应的能力，其他说明为可用能力目录：\n" + "\n".join(
        f"{item.id} ({','.join(item.modes)}): {item.instructions}" for item in catalog()
    )
