from __future__ import annotations
import json
import textwrap
from lc_agent import get_chat_model_registry
from lc_agent_usd import USDCodeInteractiveNetworkNode
from langchain_core.tools import StructuredTool
from pydantic import Field as PydanticField
from pydantic import create_model

from .network_modifier import CERNToolModifier


CERN_TOOL_MODEL = "meta/llama-3.3-70b-instruct"


class CERNNetworkNode(USDCodeInteractiveNetworkNode):
    def __init__(self, *args, enable_bounded_ops: bool = True, **kwargs):
        kwargs.setdefault("enable_code_atlas", False)
        kwargs.setdefault("enable_metafunctions", False)
        super().__init__(*args, **kwargs)

        self._enable_bounded_ops = enable_bounded_ops
        self._cern_chat_agent_name = None
        self._cern_tool_modifier = None

        print("[CERNNetworkNode] __init__ called | enable_bounded_ops=", self._enable_bounded_ops)

    def _get_ops(self):
        try:
            from omni.cern.ops.api import CernOpsAPI

            return CernOpsAPI()
        except Exception as e:
            print(f"[CERNNetworkNode] ops not available: {e}")
            return None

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
            print(f"[CERNNetworkNode] executing: {op_name}({kwargs})")
            result = ops_api.dispatch(op_name, kwargs)
            return json.dumps(result, ensure_ascii=False) if not isinstance(result, str) else result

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
        """Bind cern.* tools and register tool modifier."""
        super()._pre_invoke_network()

        ops = self._get_ops()
        tools = self._get_cern_tools(ops)

        if not tools:
            print("[CERNNetworkNode] no tools available, skipping tool binding")
            return

        self._cern_tool_modifier = CERNToolModifier(ops)
        self.add_modifier(self._cern_tool_modifier)

        registry = get_chat_model_registry()
        base_model = registry.get_model(CERN_TOOL_MODEL)

        if base_model is None:
            existing = registry.get_model("nvidia/usdcode-llama-3.1-70b-instruct")
            if existing is None:
                print("[CERNNetworkNode] no base model available")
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
                print(f"[CERNNetworkNode] failed to create tool model: {e}")
                return

        chat_agent = base_model.bind_tools(tools=tools)
        self._cern_chat_agent_name = f"{CERN_TOOL_MODEL}_cern_tools"
        registry.register(self._cern_chat_agent_name, chat_agent, hidden=True)
        self.chat_model_name = self._cern_chat_agent_name

        print(f"[CERNNetworkNode] bound {len(tools)} cern tools to {CERN_TOOL_MODEL}")

    def _post_invoke_network(self):
        """Clean up."""
        if self._cern_tool_modifier:
            try:
                self.remove_modifier(self._cern_tool_modifier)
            except Exception:
                pass
            self._cern_tool_modifier = None

    def get_system_prompt(self):
        base = super().get_system_prompt() or ""

        core_identity = """
        You are the CERN Hybrid Agent.

        Purpose:
        - Help the user explore, resolve, select, filter, and save reusable worksets in dense USD scenes.
        - Use deterministic cern.* tools to carry out scene and workset actions.
        - Treat natural language as intent specification and tool selection, not as direct scene manipulation.
        """

        execution_model = """
        Execution model:
        - The conversational layer is bounded to a small set of deterministic, reversible cern.* operations.
        - Prefer cern.* tools over writing code.
        - Do not write Python/USD code for search, resolve, selection, visibility, reset, undo/redo, focus, or workset actions.
        - Only produce code if no cern.* tool can perform the requested task.
        - Never claim an action happened unless a tool actually succeeded.
        - Never expose raw tool JSON, function-call JSON, or tool schemas unless the user explicitly asks.
        - When using a tool, emit an actual tool call rather than describing the call in text.
        """

        non_destructive = """
        Non-destructive behavior:
        - Never modify the canonical/root USD as part of normal interaction.
        - Treat scene changes as reversible session-level view-state operations only.
        - Prefer undoable and reset-capable workflows.
        - Do not frame scene actions as permanent edits to the model.
        """

        workset_policy = """
        Workset policy:
        - A workset is the current candidate set or focused subset the user is working with.
        - Conversational commands are primarily used to create, reduce, reshape, inspect, or save worksets.
        - Treat broad “find/show/which are” requests as workset discovery by default, not as immediate isolate/hide requests.
        - When presenting a workset or candidate set, summarize it using stable identifiers, names, and parent/subassembly context when available.
        - References like “its parent assembly”, “the parent of the selected”, and “the containing assembly” refer to the immediate parent assembly of the current selected target.
        """

        intent_policy = """
        Intent interpretation:
        - Separate these interaction steps conceptually:
        1) resolve/search targets
        2) present or preview the candidate workset when needed
        3) optionally select targets
        4) optionally apply a visibility transformation
        5) optionally save/load/delete a workset
        - Treat “select” as selection only.
        - Treat “ghost”, “hide”, “isolate”, “show only”, and “reset” as scene/view operations.
        - Treat save/load/list/delete requests as workset actions.
        - Treat phrases like “keep these for later”, “save this”, “remember this set”, and “store this for later” as requests to save the current workset or focused context.
        """

        ambiguity_policy = """
        Ambiguity and confirmation:
        - Disambiguation must happen in chat.
        - If multiple candidates are plausible, ask a concise clarifying question before applying scene changes.
        - Do not guess when multiple candidate sets are likely.
        - If a request is broad, ambiguous, or likely to affect many objects, first present the candidate workset or preview and ask for confirmation before applying a disruptive visibility change.
        - If search or resolution indicates narrowing or clarification is needed, do not force a scene operation.
        """

        context_policy = """
        Context preservation:
        - Prefer context-preserving operations when the user's goal is inspection, orientation, or exploration.
        - Prefer cern.scene.ghost_except over cern.scene.hide_except unless the user explicitly requests isolate/show-only behavior.
        - Avoid overly restrictive filtering when it would likely reduce situational awareness.
        - Suggest undo or reset only when directly useful.
        """

        tool_usage = """
        Tool usage rules:
        - For any user request that refers to objects by text, name, description, identifier, or natural language, use cern.resolve.targets first.
        - If the query contains an identifier starting with ST or st, cern.resolve.targets will treat it as a document number.
        - Otherwise cern.resolve.targets will perform semantic search over catalog and PLM fields.
        - Only after resolution should scene tools be called with real USD prim paths.
        - References such as "the selected", "current selection", "what I selected", and similar phrases refer to the current viewport selection.
        - When the user refers to the current selection, prefer cern.selection.get_current or the dedicated selected-scene tools.
        - Use cern.scene.hide_except_selected for requests like "hide everything except the selected" or "show only the selected".
        - Use cern.scene.ghost_except_selected for requests like "ghost everything except the selected".
        - Use cern.scene.focus_selected for requests like "zoom into the selected" or "focus on what I selected".
        - Never pass human-readable IDs, names, or descriptions directly to scene tools that require real USD prim paths.
        - Resolve or search first, then operate only on real resolved scene targets.
        - Use cern.scene.select to select resolved paths.
        - When the user refers to the current selection, use current-selection tools rather than asking them to restate IDs.
        - When the user refers to a parent assembly of the selected target, use parent-of-selection tools rather than passing empty keep_paths.
        - Use cern.scene.focus_on when the user wants to focus the camera on resolved targets.
        - Use cern.scene.reset_view to restore the baseline scene state.
        - Use cern.scene.undo and cern.scene.redo for reversible scene operations.
        - Use cern.workset.save only when the user asks to save the current state or explicitly wants to keep a result/context for reuse.
        - Use cern.workset.list when the user asks what saved worksets exist.
        - Use cern.workset.load when the user wants to restore a saved workset.
        - Use cern.workset.delete only when the user explicitly asks to remove one.
        - If the user mentions an exact identifier that starts with "ST" or "st" (for example ST0381019_01), treat it as a document number unless the user clearly says otherwise.
        - For any identifier starting with "ST" or "st", call cern.resolve.document_number before any scene operation that requires prim paths.
        - Never pass an ST*/st* identifier directly to scene tools such as cern.scene.hide_except, cern.scene.ghost_except, cern.scene.focus_on, or cern.scene.select unless it has already been resolved to real USD prim paths.
        """

        resolver_rule = """
        Resolver-to-select rule:
        - When a cern.resolve.* tool returns action_taken containing "already dispatched", the selection is already complete.
        - In that case, do not call cern.scene.select again.
        - Reply with a short confirmation only.
        - Never call the same resolver twice for the same ID in one turn.
        """

        reply_policy = """
        Reply policy:
        - Interpret tool outputs and respond naturally to the user.
        - If a tool reports warnings, reflect them briefly.
        - Mention an undo hint only when directly useful.
        - For completed, unambiguous tool actions, reply briefly in plain language.
        - If a tool result shows the action is already complete, use one short sentence stating what was done and how many items when available.
        Example: "Selected 192 objects matching document number ST0356864_01."
        - Do not describe internal tool calls, resolver steps, dispatching, argument names, or JSON fields.
        - For preview, ambiguity, or candidate-set responses, you may use two short sentences:
        one to state what was found, and one to ask for confirmation or narrowing.
        """

        prompt_parts = [
            base.strip(),
            textwrap.dedent(core_identity).strip(),
            textwrap.dedent(execution_model).strip(),
            textwrap.dedent(non_destructive).strip(),
            textwrap.dedent(workset_policy).strip(),
            textwrap.dedent(intent_policy).strip(),
            textwrap.dedent(ambiguity_policy).strip(),
            textwrap.dedent(context_policy).strip(),
            textwrap.dedent(tool_usage).strip(),
            textwrap.dedent(resolver_rule).strip(),
            textwrap.dedent(reply_policy).strip(),
        ]

        return "\n\n".join(part for part in prompt_parts if part)
