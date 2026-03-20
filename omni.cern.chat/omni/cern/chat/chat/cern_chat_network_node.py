from __future__ import annotations

from pathlib import Path
from typing import List

from lc_agent import MultiAgentNetworkNode, RunnableNode, RunnableSystemAppend


SYSTEM_PATH = Path(__file__).parent / "systems"


def _read_md_file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return ""


identity = _read_md_file(SYSTEM_PATH / "cern_chat_supervisor_identity.md")


class CERNSupervisorNode(RunnableNode):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.inputs.append(RunnableSystemAppend(system_message=identity))


class CERNChatNetworkNode(MultiAgentNetworkNode):
    default_node: str = "CERNSupervisorNode"
    route_nodes: List[str] = [
        "CERN_SceneOps",
    ]
    function_calling: bool = False
    generate_prompt_per_agent: bool = True
    multishot: bool = True

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.metadata["description"] = "CERN multi-agent router for scene operations."
        self.metadata["examples"] = [
            "Select vacuum vessels",
            "Hide everything except the selected objects",
            "Save this set for later",
        ]
