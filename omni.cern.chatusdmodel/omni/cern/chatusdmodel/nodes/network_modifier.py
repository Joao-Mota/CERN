from __future__ import annotations
import json
import re
from datetime import datetime
from lc_agent import NetworkModifier
from lc_agent.runnable_network import RunnableNetwork
from lc_agent.runnable_node import RunnableNode
from langchain_core.messages import AIMessage


class CERNToolModifier(NetworkModifier):
    """
    Handles tool call responses from the LLM:
    - Executes real structured tool calls when available
    - Falls back to parsing JSON-like function-call text when the model prints it
    - Injects the result as a ToolMessage
    - Continues the conversation so the LLM can answer naturally
    """

    SELECT_KEYWORDS = {"select", "highlight", "pick", "choose", "mark"}
    SCENE_OP_KEYWORDS = {
        "hide",
        "show",
        "isolate",
        "ghost",
        "focus",
        "only",
        "except",
        "invisible",
        "visible",
    }
    CURRENT_SELECTION_KEYWORDS = {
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
    WORKSET_SAVE_KEYWORDS = {"keep", "save", "remember", "store", "bookmark"}
    WORKSET_LATER_KEYWORDS = {"for later", "later", "for reuse", "for next time"}
    PARENT_ASSEMBLY_KEYWORDS = {
        "its parent assembly",
        "the parent assembly",
        "parent assembly",
        "parent of the selected",
        "parent of this",
        "its parent",
        "containing assembly",
    }

    SELECTED_TOOL_REWRITES = {
        "cern.scene.hide_except": "cern.scene.hide_except_selected",
        "cern.scene.ghost_except": "cern.scene.ghost_except_selected",
        "cern.scene.focus_on": "cern.scene.focus_selected",
    }

    PARENT_TOOL_REWRITES = {
        "cern.scene.hide_except": "cern.scene.hide_except_parent_of_selected",
        "cern.scene.ghost_except": "cern.scene.ghost_except_parent_of_selected",
    }

    DIRECT_COMMANDS = {
        "undo": ("cern.scene.undo", {}),
        "redo": ("cern.scene.redo", {}),
        "reset": ("cern.scene.reset_view", {}),
        "reset view": ("cern.scene.reset_view", {}),
    }

    def __init__(self, ops_api):
        super().__init__()
        self._ops = ops_api
        self._short_circuit_fired = False

    async def on_post_invoke_async(self, network: RunnableNetwork, node: RunnableNode):
        """Post-invoke hook for network nodes."""
        if not node.invoked:
            return
        if not isinstance(node.outputs, AIMessage):
            return
        if network.get_children(node):
            return

        if self._short_circuit_fired:
            print("[CERNToolModifier] short-circuit lock active — suppressing further dispatch")
            return

        user_text = self._get_latest_user_text(network).strip().lower().rstrip(".")
        direct_tool = self.DIRECT_COMMANDS.get(user_text)
        if direct_tool and self._ops:
            print(f"[CERNToolModifier] direct dispatch: {direct_tool}")
            result = self._ops.dispatch(direct_tool, {})
            ok = result.get("ok", False)
            warnings = result.get("warnings") or []

            if not ok or warnings:
                detail = "; ".join(warnings) if warnings else "unknown error"
                reply = f"Couldn't complete: {detail}."
            else:
                reply = result.get("message") or "Done."

            self._short_circuit_fired = True
            node.outputs = AIMessage(content=reply)
            node.invoked = True
            return

        print("[CERNToolModifier] outputs type:", type(node.outputs))
        print("[CERNToolModifier] outputs content:", getattr(node.outputs, "content", None))
        print("[CERNToolModifier] outputs tool_calls:", getattr(node.outputs, "tool_calls", None))

        parsed = self._try_parse_tool_call_from_text(node.outputs.content)
        if parsed:
            if self._try_inline_short_circuit_fallback(network, node, parsed):
                return
            self._process_fallback_tool_call(network, node, parsed)
            return

        if self._maybe_handle_implicit_user_intent(network, node):
            return

    def _try_inline_short_circuit_fallback(self, network, node, parsed) -> bool:
        """Attempt an inline short-circuit when the model emitted a tool call as plain text."""
        if not self._user_intent_is_select_only(network):
            return False

        name = parsed.get("name", "")
        if name not in (
            "cern.resolve.design_id",
            "cern.resolve.instance_id",
            "cern.resolve.occurrence_id",
        ):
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

        node.outputs = AIMessage(content=reply_text)
        node.invoked = True
        return True

    def _make_select_reply(self, resolver_args: dict, selected_count: int, select_result: dict) -> str:
        """Create a short deterministic user-facing reply after a select operation."""
        ok = select_result.get("ok", False)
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
        """Serialize tool results to JSON for injection into the runnable network."""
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

    def _get_latest_user_text(self, network) -> str:
        """Return the most recent user-provided message text from the network history."""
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
        return any(kw in text for kw in self.CURRENT_SELECTION_KEYWORDS)

    def _user_requests_parent_assembly_scope(self, network) -> bool:
        text = self._get_latest_user_text(network).lower()
        return any(kw in text for kw in self.PARENT_ASSEMBLY_KEYWORDS)

    def _user_requests_implicit_workset_save(self, network) -> bool:
        text = self._get_latest_user_text(network).lower()
        has_save_verb = any(kw in text for kw in self.WORKSET_SAVE_KEYWORDS)
        has_future_hint = any(kw in text for kw in self.WORKSET_LATER_KEYWORDS)
        has_selection_ref = self._user_refers_to_current_selection(network) or "this" in text or "these" in text
        return has_save_verb and (has_future_hint or has_selection_ref)

    def _generated_workset_name(self) -> str:
        return f"Saved Context {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"

    def _maybe_handle_implicit_user_intent(self, network, node) -> bool:
        """Handle implicit user intents not explicitly expressed as tool calls."""
        if not self._ops:
            return False

        if self._user_requests_implicit_workset_save(network):
            result = self._ops.dispatch(
                "cern.workset.save_current",
                {"name": self._generated_workset_name()},
            )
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
        """Rewrite tool names/arguments based on implicit user context."""
        required_arg = "prim_paths" if name == "cern.scene.focus_on" else "keep_paths"
        value = args.get(required_arg)
        has_paths = isinstance(value, list) and len(value) > 0

        if self._user_requests_parent_assembly_scope(network):
            if name in (
                "cern.selection.get_parent_paths",
                "cern.scene.hide_except_parent_of_selected",
                "cern.scene.ghost_except_parent_of_selected",
            ):
                return name, args

            rewritten_name = self.PARENT_TOOL_REWRITES.get(name)
            if rewritten_name and not has_paths:
                passthrough_args = {
                    k: v for k, v in args.items() if k not in ("prim_paths", "keep_paths")
                }
                print(f"[CERNToolModifier] rewriting {name} -> {rewritten_name} based on parent-assembly reference")
                return rewritten_name, passthrough_args

        if self._user_refers_to_current_selection(network):
            if name == "cern.selection.get_current":
                return name, args

            rewritten_name = self.SELECTED_TOOL_REWRITES.get(name)
            if rewritten_name and not has_paths:
                passthrough_args = {
                    k: v for k, v in args.items() if k not in ("prim_paths", "keep_paths")
                }
                print(f"[CERNToolModifier] rewriting {name} -> {rewritten_name} based on current-selection reference")
                return rewritten_name, passthrough_args

        return name, args

    def _maybe_seed_selection_for_relational_followup(self, network, name: str, result: dict):
        """Seed a selection in the ops backend when a resolver call implies a follow-up scope."""
        if name not in (
            "cern.resolve.design_id",
            "cern.resolve.instance_id",
            "cern.resolve.occurrence_id",
        ):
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
        """Determine whether the user's intent is purely a selection operation."""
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
                    if any(kw in lower for kw in self.SCENE_OP_KEYWORDS):
                        return False
                    if any(kw in lower for kw in self.SELECT_KEYWORDS):
                        return True
        except Exception:
            pass
        return True

    def _resolve_nested_args(self, args):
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

                    m = re.search(id_key + r'\s*=\s*["\']([^"\']+)["\']', v)
                    if not m:
                        m = re.search(id_key + r"\s*=\s*([^,\)\}]+)", v)

                    id_val = m.group(1).strip().strip('"\'') if m else None
                    if not id_val:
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
                self._short_circuit_fired = True
                ok = result.get("ok", False)
                meta = result.get("meta", {})
                warnings = result.get("warnings", [])
                affected = result.get("affected_paths", [])
                touched = meta.get("touched_count") or len(affected)
                error_text = "; ".join(warnings) if warnings else meta.get("error") or meta.get("reason") or "unknown error"

                if not ok or warnings:
                    reply_text = f"The operation could not be completed: {error_text}."
                elif isinstance(touched, int) and touched > 0:
                    reply_text = f"Done — visibility updated for {touched} object(s)."
                elif affected:
                    reply_text = f"Done — applied to {len(affected)} object(s)."
                else:
                    reply_text = "Done."

                print(f"[CERNToolModifier] fallback non-select reply: {reply_text}")
                node.outputs.content = reply_text
                node.outputs.tool_calls = []

    def _try_parse_tool_call_from_text(self, content):
        """
        Handles cases where the model prints something like:
        {"type":"function","name":"cern.catalog.status","parameters":{...}}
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

        obj = None
        try:
            obj = json.loads(text)
        except Exception:
            pass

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
