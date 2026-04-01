from __future__ import annotations

import json
import time

from lc_agent import NetworkNode, get_chat_model_registry
from langchain_core.tools import StructuredTool
from pydantic import Field as PydanticField
from pydantic import create_model

from .scene_ops_modifier import CERNToolModifier
from .scene_ops_promote_last_node_modifier import CERNSceneOpsPromoteLastNodeModifier
from .conversation_context import ConversationContext


CERN_TOOL_MODEL = "meta/llama-3.3-70b-instruct"


class CERNSceneOpsNetworkNode(NetworkNode):
    default_node: str = "CERNSceneOpsNode"

    def __init__(self, *args, enable_bounded_ops: bool = True, **kwargs):
        super().__init__(*args, **kwargs)

        self._enable_bounded_ops = enable_bounded_ops
        self._cern_chat_agent_name = None
        self._cern_tool_modifier = None
        self._pending_resolution_state = None
        self._selection_followup_state = None
        self._conversation_context = ConversationContext()

        self.metadata["description"] = "CERN scene operations agent for selection, filtering, focus, and worksets."
        self.metadata["examples"] = [
            "Select vacuum vessels",
            "Hide everything except the selected objects",
            "Focus on ST0381019_01",
            "Save this set for later",
        ]

        print(f"[NODE __init__] id={id(self)}")
        print(f"[NODE pre] id={id(self)} pending={self._pending_resolution_state}")

    def _get_ops(self):
        try:
            from omni.cern.ops.api import CernOpsAPI
            return CernOpsAPI()
        except Exception as e:
            print(f"[CERNSceneOpsNetworkNode] ops not available: {e}")
            return None
        
    def get_conversation_context(self) -> ConversationContext:
        return self._conversation_context

    def _json_type_to_python_type(self, prop_info: dict):
        prop_type = prop_info.get("type", "string")
        if prop_type == "array":
            return list
        if prop_type == "boolean":
            return bool
        if prop_type == "integer":
            return int
        if prop_type == "number":
            return float
        return str

    def _make_run_fn(self, op_name, ops_api):
        def _run(**kwargs):
            print(f"[CERNSceneOpsNetworkNode] executing: {op_name}({kwargs})")
            result = ops_api.dispatch(op_name, kwargs)
            if isinstance(result, str):
                return result
            return f"TOOL_RESULT: {json.dumps(result, ensure_ascii=False)}"
        return _run

    def _build_args_model(self, tool_name: str, parameters: dict):
        props = parameters.get("properties", {}) or {}
        required = parameters.get("required", []) or []

        fields = {}
        for prop_name, prop_info in props.items():
            field_type = self._json_type_to_python_type(prop_info)

            if prop_name in required:
                fields[prop_name] = (
                    field_type,
                    PydanticField(description=prop_info.get("description", "")),
                )
            else:
                default = prop_info.get("default", None)
                fields[prop_name] = (
                    field_type,
                    PydanticField(
                        default=default,
                        description=prop_info.get("description", ""),
                    ),
                )

        return create_model(f"{tool_name.replace('.', '_')}_args", **fields) if fields else None

    def _get_cern_tools(self, ops):
        if ops is None:
            return []

        tools = []
        for spec in ops.tool_specs():
            fn = spec.get("function", {})
            name = fn.get("name")
            description = fn.get("description", "")
            parameters = fn.get("parameters", {}) or {}

            if not name:
                continue

            args_model = self._build_args_model(name, parameters)

            cern_tool = StructuredTool(
                name=name,
                description=description,
                func=self._make_run_fn(name, ops),
                args_schema=args_model,
            )
            tools.append(cern_tool)

        return tools

    def _pre_invoke_network(self):

        t0 = time.perf_counter()
        print("[TIMING] _pre_invoke_network:start")

        super()._pre_invoke_network()
        self.add_modifier(CERNSceneOpsPromoteLastNodeModifier())

        print(f"[TIMING] _pre_invoke_network: after super/add_modifier {time.perf_counter() - t0:.3f}s")

        print(f"[NODE pre] id={id(self)} pending={self._pending_resolution_state}")

        ops = self._get_ops()
        tools = self._get_cern_tools(ops)

        print(f"[TIMING] _pre_invoke_network: ops+tools ready {time.perf_counter() - t0:.3f}s tools={len(tools)}")

        if not tools:
            print("[CERNSceneOpsNetworkNode] no tools available, skipping tool binding")
            return

        registry = get_chat_model_registry()
        base_model = registry.get_model(CERN_TOOL_MODEL)

        print(f"[TIMING] _pre_invoke_network: base model lookup {time.perf_counter() - t0:.3f}s base_model={base_model is not None}")

        if base_model is None:
            existing = registry.get_model("nvidia/usdcode-llama-3.1-70b-instruct")
            if existing is None:
                print("[CERNSceneOpsNetworkNode] no base model available")
                return

            try:
                from omni.ai.chat_usd.bundle.chat_models.chat_nvnim import ChatNVNIM

                base_model = ChatNVNIM(
                    model=CERN_TOOL_MODEL,
                    base_url=existing.openai_api_base,
                    api_key=existing.openai_api_key,
                )
                registry.register(CERN_TOOL_MODEL, base_model, hidden=True)
            except Exception as e:
                print(f"[CERNSceneOpsNetworkNode] failed to create tool model: {e}")
                return

        self._cern_tool_modifier = CERNToolModifier(ops, owner_node=self, llm=base_model)
        self.add_modifier(self._cern_tool_modifier)

        print(f"[TIMING] _pre_invoke_network: modifier setup {time.perf_counter() - t0:.3f}s")

        print(f"[CERNSceneOpsNetworkNode] modifier created: {self._cern_tool_modifier}")
        print(f"[CERNSceneOpsNetworkNode] modifier classifier: {getattr(self._cern_tool_modifier, '_intent_classifier', None)}")

        chat_agent = base_model.bind_tools(tools=tools)
        print(f"[TIMING] _pre_invoke_network: bind_tools {time.perf_counter() - t0:.3f}s")
        self._cern_chat_agent_name = f"{CERN_TOOL_MODEL}_cern_tools"
        registry.register(self._cern_chat_agent_name, chat_agent, hidden=True)
        self.chat_model_name = self._cern_chat_agent_name

        print(f"[TIMING] _pre_invoke_network: total {time.perf_counter() - t0:.3f}s")
        print(f"[CERNSceneOpsNetworkNode] bound {len(tools)} cern tools to {CERN_TOOL_MODEL}")

    def _post_invoke_network(self):
        print(f"[NODE post] id={id(self)} pending={self._pending_resolution_state}")
        if self._cern_tool_modifier:
            try:
                self.remove_modifier(self._cern_tool_modifier)
            except Exception:
                pass
            self._cern_tool_modifier = None

        try:
            super()._post_invoke_network()
        except Exception:
            pass
