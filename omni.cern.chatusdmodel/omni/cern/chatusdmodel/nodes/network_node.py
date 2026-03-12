from lc_agent_usd import USDCodeInteractiveNetworkNode
from lc_agent import get_chat_model_registry, NetworkModifier
from lc_agent.runnable_network import RunnableNetwork
from lc_agent.runnable_node import RunnableNode
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool
from pydantic import create_model, Field as PydanticField
import textwrap
import json
import re

# Model that supports function calling on NVIDIA API
CERN_TOOL_MODEL = "meta/llama-3.3-70b-instruct"


class CERNToolModifier(NetworkModifier):
    """
    Handles tool call responses from the LLM:
    - Executes real structured tool calls when available
    - Falls back to parsing JSON-like function-call text when the model prints it
    - Injects the result as a ToolMessage
    - Continues the conversation so the LLM can answer naturally
    """

    def __init__(self, ops_api):
        super().__init__()
        self._ops = ops_api
        # Set to True after a short-circuit select fires to prevent the
        # follow-up LLM node from triggering another tool dispatch loop.
        self._short_circuit_fired = False

    async def on_post_invoke_async(self, network: RunnableNetwork, node: RunnableNode):
        if not node.invoked:
            return
        if not isinstance(node.outputs, AIMessage):
            return
        if network.get_children(node):
            return  # already handled

        if self._short_circuit_fired:
            print("[CERNToolModifier] short-circuit lock active — suppressing further dispatch")
            return

        tool_calls = getattr(node.outputs, "tool_calls", None)
        print("[CERNToolModifier] outputs type:", type(node.outputs))
        print("[CERNToolModifier] outputs content:", getattr(node.outputs, "content", None))
        print("[CERNToolModifier] outputs tool_calls:", getattr(node.outputs, "tool_calls", None))

        if tool_calls:
            # Check if this is a resolver call that can short-circuit
            if self._try_inline_short_circuit(network, node, tool_calls):
                return
            self._process_structured_tool_calls(network, node, tool_calls)
            return

        parsed = self._try_parse_tool_call_from_text(node.outputs.content)
        if parsed:
            if self._try_inline_short_circuit_fallback(network, node, parsed):
                return
            self._process_fallback_tool_call(network, node, parsed)
            return

        if self._maybe_handle_implicit_user_intent(network, node):
            return

    def _try_inline_short_circuit(self, network, node, tool_calls) -> bool:
        """
        If the only tool call is a resolver and paths are found, execute resolve+select
        and set the reply directly on the current node. Returns True if handled.
        """
        if len(tool_calls) != 1:
            return False
        if not self._user_intent_is_select_only(network):
            return False
        tool_call = tool_calls[0]
        name = tool_call.get("name", "")
        if name not in ("cern.resolve.design_id", "cern.resolve.instance_id", "cern.resolve.occurrence_id"):
            return False

        args = {k: v for k, v in (tool_call.get("args") or {}).items()
                if k not in ("args", "config", "kwargs", "run_manager")}

        result = self._ops.dispatch(name, args)
        affected_paths = result.get("affected_paths", [])
        next_step = result.get("next_step", "")

        if not next_step.startswith("Call cern.scene.select") or not affected_paths:
            return False

        self._short_circuit_fired = True
        print(f"[CERNToolModifier] inline short-circuit select for {len(affected_paths)} path(s)")
        select_result = self._ops.dispatch("cern.scene.select", {"prim_paths": affected_paths})
        selected_count = len(select_result.get("affected_paths") or [])
        reply_text = self._make_select_reply(args, selected_count, select_result)
        print(f"[CERNToolModifier] inline reply: {reply_text}")

        # Set outputs AND invoked=True so the framework sees this node as
        # fully complete and does not spin waiting for child nodes.
        node.outputs = AIMessage(content=reply_text)
        node.invoked = True
        return True

    def _try_inline_short_circuit_fallback(self, network, node, parsed) -> bool:
        """Same as above but for the text-fallback path."""
        if not self._user_intent_is_select_only(network):
            return False

        name = parsed.get("name", "")
        if name not in ("cern.resolve.design_id", "cern.resolve.instance_id", "cern.resolve.occurrence_id"):
            return False

        args = parsed.get("arguments", {}) or {}
        result = self._ops.dispatch(name, args)
        affected_paths = result.get("affected_paths", [])
        next_step = result.get("next_step", "")

        if not next_step.startswith("Call cern.scene.select") or not affected_paths:
            return False

        self._short_circuit_fired = True
        print(f"[CERNToolModifier] inline fallback short-circuit select for {len(affected_paths)} path(s)")
        select_result = self._ops.dispatch("cern.scene.select", {"prim_paths": affected_paths})
        selected_count = len(select_result.get("affected_paths") or [])
        reply_text = self._make_select_reply(args, selected_count, select_result)
        print(f"[CERNToolModifier] inline reply: {reply_text}")

        # Set outputs AND invoked=True so the framework sees this node as
        # fully complete and does not spin waiting for child nodes.
        node.outputs = AIMessage(content=reply_text)
        node.invoked = True
        return True

    def _make_select_reply(self, resolver_args: dict, selected_count: int, select_result: dict) -> str:
        """Build a deterministic one-sentence reply for a completed select operation."""
        ok = select_result.get("ok", False)
        # Extract the ID that was resolved, whichever key was used
        id_value = (
            resolver_args.get("design_id")
            or resolver_args.get("instance_id")
            or resolver_args.get("occurrence_id")
            or "the requested element"
        )
        if not ok:
            return f"I couldn't select {id_value} — the operation failed."
        if selected_count == 0:
            return f"No objects matching {id_value} were found in the scene."
        if selected_count == 1:
            return f"Selected 1 instance of {id_value}."
        return f"Selected {selected_count} instances of {id_value}."

    def _normalize_tool_content(self, result: dict) -> str:
        try:
            return json.dumps(result, ensure_ascii=False)
        except Exception as e:
            return json.dumps(
                {
                    "ok": False,
                    "warnings": [f"tool_result_serialization_failed: {e}"],
                    "affected_paths": [],
                    "undo_hint": "No changes were applied.",
                    "meta": {},
                },
                ensure_ascii=False,
            )

    def _process_structured_tool_calls(self, network: RunnableNetwork, node: RunnableNode, tool_calls):
        from lc_agent.runnable_utils import RunnableToolNode
        from lc_agent.node_factory import get_node_factory

        for tool_call in tool_calls:
            name = tool_call.get("name")
            args = tool_call.get("args", {}) or {}
            tool_call_id = tool_call.get("id", "unknown")

            clean_args = {
                k: v
                for k, v in args.items()
                if k not in ("args", "config", "kwargs", "run_manager")
            }

            name, clean_args = self._rewrite_tool_call_for_context(network, name, clean_args)
            print(f"[CERNToolModifier] structured dispatch: {name}({clean_args})")

            if self._ops and self._ops.can_handle(name):
                result = self._ops.dispatch(name, clean_args)
                self._maybe_seed_selection_for_relational_followup(network, name, result)
            else:
                result = {
                    "ok": False,
                    "affected_paths": [],
                    "warnings": [f"Unknown tool: {name}"],
                    "undo_hint": "No changes were applied.",
                    "meta": {"tool": name},
                }

            # For resolver tools that will short-circuit into select,
            # store the paths for dispatch but inject a compact summary into
            # the conversation to avoid bloating context with long path lists.
            next_step = result.get("next_step", "")
            affected_paths = result.get("affected_paths", [])
            will_short_circuit = (
                next_step.startswith("Call cern.scene.select")
                and affected_paths
                and self._ops
                and self._user_intent_is_select_only(network)
            )
            if will_short_circuit:
                # Use "action_taken" (past tense) so the follow-up LLM node knows
                # select was already dispatched and does NOT attempt to call it again.
                compact_result = {
                    "ok": result.get("ok"),
                    "resolved_count": len(affected_paths),
                    "can_select": result.get("can_select"),
                    "action_taken": f"select already dispatched for {len(affected_paths)} path(s).",
                }
                content = self._normalize_tool_content(compact_result)
            else:
                content = self._normalize_tool_content(result)

            with network:
                tool_node = RunnableToolNode(content, tool_call_id, status="success")
                node >> tool_node

                # Short-circuit: if resolver returned paths and requests select,
                # dispatch cern.scene.select immediately without an LLM round trip.
                if will_short_circuit:
                    self._short_circuit_fired = True  # set before building nodes
                    print(f"[CERNToolModifier] short-circuit select for {len(affected_paths)} path(s)")
                    select_result = self._ops.dispatch("cern.scene.select", {"prim_paths": affected_paths})
                    selected_count = len(select_result.get("affected_paths") or [])

                    # Build the reply ourselves — no LLM round-trip needed.
                    reply_text = self._make_select_reply(clean_args, selected_count, select_result)
                    print(f"[CERNToolModifier] injecting synthetic reply: {reply_text}")

                    select_tool_id = f"shortcircuit_select_{tool_call_id}"
                    compact_select = json.dumps({
                        "ok": select_result.get("ok", False),
                        "selected_count": selected_count,
                    }, ensure_ascii=False)
                    select_tool_node = RunnableToolNode(compact_select, select_tool_id, status="success")
                    tool_node >> select_tool_node

                    reply_node = get_node_factory().create_node(network.default_node)
                    reply_node.outputs = AIMessage(content=reply_text)
                    reply_node.invoked = True
                    select_tool_node >> reply_node
                else:
                    followup_node = get_node_factory().create_node(network.default_node)
                    tool_node >> followup_node

    _SELECT_KEYWORDS = {"select", "highlight", "pick", "choose", "mark"}
    _SCENE_OP_KEYWORDS = {"hide", "show", "isolate", "ghost", "focus", "only", "except", "invisible", "visible"}
    _CURRENT_SELECTION_KEYWORDS = {
        "the selected",
        "selected items",
        "selected item",
        "selected objects",
        "current selection",
        "what i selected",
        "what i've selected",
        "what i have selected",
        "my selection",
        "these",
        "this selection",
    }
    _WORKSET_SAVE_KEYWORDS = {
        "keep", "save", "remember", "store", "bookmark"
    }
    _WORKSET_LATER_KEYWORDS = {
        "for later", "later", "for reuse", "for next time"
    }
    _PARENT_ASSEMBLY_KEYWORDS = {
        "its parent assembly",
        "the parent assembly",
        "parent assembly",
        "parent of the selected",
        "parent of this",
        "its parent",
        "containing assembly",
    }
    _SELECTED_TOOL_REWRITES = {
        "cern.scene.hide_except": "cern.scene.hide_except_selected",
        "cern.scene.ghost_except": "cern.scene.ghost_except_selected",
        "cern.scene.focus_on": "cern.scene.focus_selected",
    }
    _PARENT_TOOL_REWRITES = {
        "cern.scene.hide_except": "cern.scene.hide_except_parent_of_selected",
        "cern.scene.ghost_except": "cern.scene.ghost_except_parent_of_selected",
    }

    def _get_latest_user_text(self, network) -> str:
        try:
            parents = network.parents or []
            for parent in reversed(parents):
                if hasattr(parent, "human_message") and parent.human_message:
                    return str(parent.human_message or "")
                if hasattr(parent, "outputs") and parent.outputs:
                    content = getattr(parent.outputs, "content", "") or ""
                    if content:
                        return str(content)
        except Exception:
            pass
        return ""

    def _user_refers_to_current_selection(self, network) -> bool:
        text = self._get_latest_user_text(network).lower()
        return any(kw in text for kw in self._CURRENT_SELECTION_KEYWORDS)

    def _user_requests_parent_assembly_scope(self, network) -> bool:
        text = self._get_latest_user_text(network).lower()
        return any(kw in text for kw in self._PARENT_ASSEMBLY_KEYWORDS)

    def _user_requests_implicit_workset_save(self, network) -> bool:
        text = self._get_latest_user_text(network).lower()
        has_save_verb = any(kw in text for kw in self._WORKSET_SAVE_KEYWORDS)
        has_future_hint = any(kw in text for kw in self._WORKSET_LATER_KEYWORDS)
        has_selection_ref = self._user_refers_to_current_selection(network) or "this" in text or "these" in text
        return has_save_verb and (has_future_hint or has_selection_ref)

    def _generated_workset_name(self) -> str:
        from datetime import datetime
        return f"Saved Context {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"

    def _maybe_handle_implicit_user_intent(self, network, node) -> bool:
        if not self._ops:
            return False

        if self._user_requests_implicit_workset_save(network):
            result = self._ops.dispatch("cern.workset.save_current", {"name": self._generated_workset_name()})
            self._short_circuit_fired = True

            if not result.get("ok", False):
                warnings = result.get("warnings") or []
                detail = "; ".join(warnings) if warnings else "the current context could not be saved"
                reply_text = f"I couldn't save this for later: {detail}."
            else:
                meta = result.get("meta") or {}
                workset = meta.get("workset") or {}
                workset_name = workset.get("name") or "the current context"
                reply_text = f"Saved {workset_name} for later."

            node.outputs = AIMessage(content=reply_text)
            node.invoked = True
            print(f"[CERNToolModifier] implicit workset-save reply: {reply_text}")
            return True

        return False

    def _rewrite_tool_call_for_context(self, network, name: str, args: dict):
        required_arg = "prim_paths" if name == "cern.scene.focus_on" else "keep_paths"
        value = args.get(required_arg)
        has_paths = isinstance(value, list) and len(value) > 0

        if self._user_requests_parent_assembly_scope(network):
            if name in ("cern.selection.get_parent_paths", "cern.scene.hide_except_parent_of_selected", "cern.scene.ghost_except_parent_of_selected"):
                return name, args
            rewritten_name = self._PARENT_TOOL_REWRITES.get(name)
            if rewritten_name and not has_paths:
                passthrough_args = {
                    k: v
                    for k, v in args.items()
                    if k not in ("prim_paths", "keep_paths")
                }
                print(f"[CERNToolModifier] rewriting {name} -> {rewritten_name} based on parent-assembly reference")
                return rewritten_name, passthrough_args

        if self._user_refers_to_current_selection(network):
            if name == "cern.selection.get_current":
                return name, args
            rewritten_name = self._SELECTED_TOOL_REWRITES.get(name)
            if rewritten_name and not has_paths:
                passthrough_args = {
                    k: v
                    for k, v in args.items()
                    if k not in ("prim_paths", "keep_paths")
                }
                print(f"[CERNToolModifier] rewriting {name} -> {rewritten_name} based on current-selection reference")
                return rewritten_name, passthrough_args

        return name, args

    def _maybe_seed_selection_for_relational_followup(self, network, name: str, result: dict):
        if name not in ("cern.resolve.design_id", "cern.resolve.instance_id", "cern.resolve.occurrence_id"):
            return
        if not self._ops:
            return
        if not self._user_requests_parent_assembly_scope(network):
            return

        affected_paths = result.get("affected_paths") or []
        if not affected_paths:
            return

        print(f"[CERNToolModifier] seeding selection for parent-assembly follow-up with {len(affected_paths)} path(s)")
        self._ops.dispatch("cern.scene.select", {"prim_paths": affected_paths})

    def _user_intent_is_select_only(self, network):
        try:
            parents = network.parents or []
            for parent in parents:
                content = ""
                if hasattr(parent, "outputs") and parent.outputs:
                    content = str(getattr(parent.outputs, "content", "") or "")
                elif hasattr(parent, "human_message"):
                    content = str(parent.human_message or "")
                if content:
                    lower = content.lower()
                    if any(kw in lower for kw in self._SCENE_OP_KEYWORDS):
                        return False
                    if any(kw in lower for kw in self._SELECT_KEYWORDS):
                        return True
        except Exception:
            pass
        return True

    def _resolve_nested_args(self, args):
        import re
        resolved = {}
        for k, v in args.items():
            if isinstance(v, dict) and "function_name" in v:
                fn_name = v.get("function_name", "")
                fn_args = v.get("args", [])
                id_key = None
                if fn_name == "cern.resolve.design_id":
                    id_key = "design_id"
                elif fn_name == "cern.resolve.instance_id":
                    id_key = "instance_id"
                elif fn_name == "cern.resolve.occurrence_id":
                    id_key = "occurrence_id"
                if id_key and fn_args and self._ops and self._ops.can_handle(fn_name):
                    call_args = {id_key: fn_args[0]}
                    print(f"[CERNToolModifier] resolving nested dict arg {k}: {fn_name}({call_args})")
                    sub_result = self._ops.dispatch(fn_name, call_args)
                    resolved[k] = sub_result.get("affected_paths", [])
                else:
                    resolved[k] = v
            elif isinstance(v, str) and "cern.resolve." in v:
                found = False
                for fn_name, id_key in [
                    ("cern.resolve.design_id", "design_id"),
                    ("cern.resolve.instance_id", "instance_id"),
                    ("cern.resolve.occurrence_id", "occurrence_id"),
                ]:
                    if fn_name not in v:
                        continue
                    # Extract quoted value
                    m = re.search(id_key + r'\s*=\s*["\']([^"\']+)["\']', v)
                    if not m:
                        m = re.search(id_key + r'\s*=\s*([^,\)\}]+)', v)
                    id_val = m.group(1).strip().strip('"\'') if m else None
                    if not id_val:
                        # Try any quoted string in the expression
                        m2 = re.search(r'["\x27]([^"\x27]+)["\x27]', v)
                        id_val = m2.group(1) if m2 else None
                    if id_val and self._ops and self._ops.can_handle(fn_name):
                        call_args = {id_key: id_val}
                        print(f"[CERNToolModifier] resolving nested string arg {k}: {fn_name}({call_args})")
                        sub_result = self._ops.dispatch(fn_name, call_args)
                        resolved[k] = sub_result.get("affected_paths", [])
                        found = True
                        break
                if not found:
                    resolved[k] = v
            else:
                # Handle stringified list e.g. "['path1', 'path2']"
                if isinstance(v, str):
                    stripped = v.strip()
                    if stripped.startswith("[") and stripped.endswith("]"):
                        try:
                            import ast as _ast
                            parsed_list = _ast.literal_eval(stripped)
                            if isinstance(parsed_list, list):
                                resolved[k] = parsed_list
                                continue
                        except Exception:
                            pass
                resolved[k] = v
        return resolved

    def _process_fallback_tool_call(self, network: RunnableNetwork, node: RunnableNode, parsed: dict):
        from lc_agent.runnable_utils import RunnableToolNode
        from lc_agent.node_factory import get_node_factory

        name = parsed.get("name")
        args = parsed.get("arguments", {}) or {}
        tool_call_id = f"fallback_{name}"

        args = self._resolve_nested_args(args)
        name, args = self._rewrite_tool_call_for_context(network, name, args)

        print(f"[CERNToolModifier] fallback dispatch: {name}({args})")

        if self._ops and self._ops.can_handle(name):
            result = self._ops.dispatch(name, args)
            self._maybe_seed_selection_for_relational_followup(network, name, result)
        else:
            result = {
                "ok": False,
                "affected_paths": [],
                "warnings": [f"Unknown tool: {name}"],
                "undo_hint": "No changes were applied.",
                "meta": {"tool": name},
            }

        next_step = result.get("next_step", "")
        affected_paths = result.get("affected_paths", [])
        will_short_circuit = (
            next_step.startswith("Call cern.scene.select")
            and affected_paths
            and self._ops
            and self._user_intent_is_select_only(network)
        )

        if will_short_circuit:
            compact_result = {
                "ok": result.get("ok"),
                "resolved_count": len(affected_paths),
                "can_select": result.get("can_select"),
                "action_taken": f"select already dispatched for {len(affected_paths)} path(s).",
            }
            content = self._normalize_tool_content(compact_result)
        else:
            content = self._normalize_tool_content(result)

        with network:
            tool_node = RunnableToolNode(content, tool_call_id, status="success")
            node >> tool_node

            if will_short_circuit:
                self._short_circuit_fired = True
                print(f"[CERNToolModifier] fallback short-circuit select for {len(affected_paths)} path(s)")
                select_result = self._ops.dispatch("cern.scene.select", {"prim_paths": affected_paths})
                selected_count = len(select_result.get("affected_paths") or [])
                reply_text = self._make_select_reply(args, selected_count, select_result)
                print(f"[CERNToolModifier] reply: {reply_text}")
                node.outputs.content = reply_text
                node.outputs.tool_calls = []
            else:
                # Non-select tool dispatched — terminate directly, no followup node.
                self._short_circuit_fired = True
                ok = result.get("ok", False)
                meta = result.get("meta", {})
                warnings = result.get("warnings", [])
                affected = result.get("affected_paths", [])
                touched = meta.get("touched_count") or len(affected)
                error_text = '; '.join(warnings) if warnings else meta.get("error") or meta.get("reason") or "unknown error"
                if not ok or warnings:
                    reply_text = f"The operation could not be completed: {error_text}."
                elif isinstance(touched, int) and touched > 0:
                    reply_text = f"Done \u2014 visibility updated for {touched} object(s)."
                elif affected:
                    reply_text = f"Done \u2014 applied to {len(affected)} object(s)."
                else:
                    reply_text = "Done."
                print(f"[CERNToolModifier] fallback non-select reply: {reply_text}")
                node.outputs.content = reply_text
                node.outputs.tool_calls = []

    def _try_parse_tool_call_from_text(self, content):
        """
        Handles cases where the model prints something like:
        {"type":"function","name":"cern.catalog.status","parameters":{...}}

        Returns:
            {"name": "...", "arguments": {...}}
        or None
        """
        if not content:
            return None

        if isinstance(content, list):
            try:
                content = " ".join(str(x) for x in content)
            except Exception:
                content = str(content)

        text = str(content).strip()
        if "cern." not in text:
            return None

        # Try direct JSON parse first
        obj = None
        try:
            obj = json.loads(text)
        except Exception:
            pass

        # Try extracting the first {...} block
        if obj is None:
            m = re.search(r"\{.*\}", text, re.DOTALL)
            if m:
                try:
                    obj = json.loads(m.group(0))
                except Exception:
                    obj = None

        if not isinstance(obj, dict):
            return None

        name = obj.get("name")
        if not isinstance(name, str) or not name.startswith("cern."):
            return None

        params = obj.get("parameters", {}) or {}
        if not isinstance(params, dict):
            params = {}

        clean_args = {
            k: v
            for k, v in params.items()
            if k not in ("args", "config", "kwargs", "run_manager")
        }

        return {
            "name": name,
            "arguments": clean_args,
        }


class CERNNetworkNode(USDCodeInteractiveNetworkNode):
    """
    CERN Hybrid Agent: understands user intent and dispatches
    deterministic cern.* operations via omni.cern.ops.
    """

    def __init__(self, *args, enable_bounded_ops: bool = True, **kwargs):
        # Disable RAG modifiers - CERN agent doesn't need USD code RAG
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
                        PydanticField(default=default, description=prop_info.get("description", "")),
                    )

            def make_run_fn(op_name, ops_api):
                def _run(**kwargs):
                    print(f"[CERNNetworkNode] executing: {op_name}({kwargs})")
                    result = ops_api.dispatch(op_name, kwargs)
                    return json.dumps(result, ensure_ascii=False) if not isinstance(result, str) else result
                return _run

            ArgsModel = create_model(f"{name.replace('.', '_')}_args", **fields) if fields else None

            cern_tool = StructuredTool(
                name=name,
                description=description,
                func=make_run_fn(name, ops),
                args_schema=ArgsModel,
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

        # Add tool dispatch modifier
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

    async def _astream_chat_model(self, chat_model, chat_model_input, invoke_input, config, **kwargs):
        """
        Override streaming to intercept resolver tool calls and short-circuit inline.

        When the model streams a resolver call (structured or JSON text), we:
        1. Buffer all tokens silently
        2. Parse the result
        3. If it's a resolver → select short-circuit, yield the final reply text directly
        4. Otherwise yield the buffered tokens normally

        This ensures the UI never renders intermediate JSON or tool call output.
        """
        from lc_agent.runnable_node import AINodeMessageChunk
        from langchain_core.messages import AIMessageChunk

        # Buffer the full stream first
        buffered_chunks = []
        merged_content = ""
        merged_tool_calls = []

        async for item in super()._astream_chat_model(chat_model, chat_model_input, invoke_input, config, **kwargs):
            buffered_chunks.append(item)
            if hasattr(item, "content") and isinstance(item.content, str):
                merged_content += item.content
            if hasattr(item, "tool_calls") and item.tool_calls:
                merged_tool_calls.extend(item.tool_calls)
            if hasattr(item, "tool_call_chunks") and item.tool_call_chunks:
                # Accumulate tool call chunks for structured calls
                for tc in item.tool_call_chunks:
                    if tc.get("args"):
                        merged_tool_calls.append(tc)

        # Check if this is a structured resolver tool call
        ops = self._get_ops()
        if ops and self._cern_tool_modifier:
            # Try structured tool calls first
            if merged_tool_calls:
                resolver_names = ("cern.resolve.design_id", "cern.resolve.instance_id", "cern.resolve.occurrence_id")
                resolver_calls = [tc for tc in merged_tool_calls if tc.get("name") in resolver_names]
                if len(resolver_calls) == 1:
                    tc = resolver_calls[0]
                    args = {k: v for k, v in (tc.get("args") or {}).items()
                            if k not in ("args", "config", "kwargs", "run_manager")}
                    result = ops.dispatch(tc["name"], args)
                    affected_paths = result.get("affected_paths", [])
                    next_step = result.get("next_step", "")
                    if next_step.startswith("Call cern.scene.select") and affected_paths and self._cern_tool_modifier._user_intent_is_select_only(self):
                        self._cern_tool_modifier._short_circuit_fired = True
                        select_result = ops.dispatch("cern.scene.select", {"prim_paths": affected_paths})
                        selected_count = len(select_result.get("affected_paths") or [])
                        reply_text = self._cern_tool_modifier._make_select_reply(args, selected_count, select_result)
                        print(f"[CERNNetworkNode] stream intercept (structured): {reply_text}")
                        yield AINodeMessageChunk(content=reply_text, node=self)
                        return

            # Try fallback text parse
            if merged_content and not merged_tool_calls:
                parsed = self._cern_tool_modifier._try_parse_tool_call_from_text(merged_content)
                if parsed:
                    name = parsed.get("name", "")
                    resolver_names = ("cern.resolve.design_id", "cern.resolve.instance_id", "cern.resolve.occurrence_id")
                    if name in resolver_names:
                        args = parsed.get("arguments", {}) or {}
                        result = ops.dispatch(name, args)
                        affected_paths = result.get("affected_paths", [])
                        next_step = result.get("next_step", "")
                        if next_step.startswith("Call cern.scene.select") and affected_paths and self._cern_tool_modifier._user_intent_is_select_only(self):
                            self._cern_tool_modifier._short_circuit_fired = True
                            select_result = ops.dispatch("cern.scene.select", {"prim_paths": affected_paths})
                            selected_count = len(select_result.get("affected_paths") or [])
                            reply_text = self._cern_tool_modifier._make_select_reply(args, selected_count, select_result)
                            print(f"[CERNNetworkNode] stream intercept (fallback): {reply_text}")
                            yield AINodeMessageChunk(content=reply_text, node=self)
                            return

        # Not a short-circuit case — yield buffered chunks normally
        for chunk in buffered_chunks:
            yield chunk

        self.chat_model_name = None
        self._cern_chat_agent_name = None
        super()._post_invoke_network()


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
        - To find objects from natural language, use cern.search.text first.
        - If exact IDs are given, prefer cern.resolve.design_id, cern.resolve.instance_id, or cern.resolve.occurrence_id.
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
        Example: "Selected 192 instances of ST0356864_01."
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



    