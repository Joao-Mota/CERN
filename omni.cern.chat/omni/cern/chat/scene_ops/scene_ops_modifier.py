from __future__ import annotations

import ast
import json
import re
from datetime import datetime
from unittest import result

from lc_agent import NetworkModifier
from lc_agent.runnable_network import RunnableNetwork
from lc_agent.runnable_node import RunnableNode


class CERNToolModifier(NetworkModifier):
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
        self._pending_resolution = None

    async def on_post_invoke_async(self, network: RunnableNetwork, node: RunnableNode):
        if not node.invoked:
            return
        if not hasattr(node, "outputs") or node.outputs is None:
            return
        if not hasattr(node.outputs, "content"):
            return

        children = network.get_children(node)
        if children:
            print(f"[CERNToolModifier] node already has {len(children)} child(ren) - continuing anyway")

        if self._short_circuit_fired:
            print("[CERNToolModifier] short-circuit lock active - suppressing further dispatch")
            return
        
        if self._maybe_handle_pending_followup(network, node):
            return

        user_text = self._get_latest_user_text(network).strip().lower().rstrip(".")
        direct_tool = self.DIRECT_COMMANDS.get(user_text)
        if direct_tool and self._ops:
            tool_name, tool_args = direct_tool
            print(f"[CERNToolModifier] direct dispatch: {tool_name}({tool_args})")
            result = self._ops.dispatch(tool_name, tool_args)
            ok = result.get("ok", False)
            warnings = result.get("warnings") or []

            if not ok or warnings:
                detail = "; ".join(warnings) if warnings else "unknown error"
                reply_text = f"Couldn't complete: {detail}."
            else:
                reply_text = result.get("message") or "Done."

            self._short_circuit_fired = True
            self._set_node_reply(node, reply_text, network)
            return

        tool_calls = getattr(node.outputs, "tool_calls", None) or []
        if tool_calls:
            print(f"[CERNToolModifier] structured tool_calls detected: {tool_calls}")
            self._process_structured_tool_call(network, node, tool_calls[0])
            return

        parsed = self._try_parse_tool_call_from_text(getattr(node.outputs, "content", None))
        if parsed:
            self._process_fallback_tool_call(network, node, parsed)
            return

        if self._maybe_handle_implicit_user_intent(network, node):
            return

    def _set_node_reply(self, node: RunnableNode, reply_text: str, network: RunnableNetwork | None = None):
        if hasattr(node.outputs, "content"):
            node.outputs.content = reply_text
        if hasattr(node.outputs, "tool_calls"):
            node.outputs.tool_calls = []
        if hasattr(node.outputs, "raw_content"):
            node.outputs.raw_content = reply_text
        if hasattr(node.outputs, "text"):
            node.outputs.text = reply_text

        print(f"[CERNToolModifier] rewritten content: {getattr(node.outputs, 'content', None)}")
        node.invoked = True

        if network is not None:
            self._set_wrapper_reply(network, node, reply_text)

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

            self._set_node_reply(node, reply_text, network)
            print(f"[CERNToolModifier] implicit workset-save reply: {reply_text}")
            return True

        return False

    def _rewrite_tool_call_for_context(self, network, name: str, args: dict):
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
                passthrough_args = {k: v for k, v in args.items() if k not in ("prim_paths", "keep_paths")}
                print(f"[CERNToolModifier] rewriting {name} -> {rewritten_name} based on parent-assembly reference")
                return rewritten_name, passthrough_args

        if self._user_refers_to_current_selection(network):
            if name == "cern.selection.get_current":
                return name, args

            rewritten_name = self.SELECTED_TOOL_REWRITES.get(name)
            if rewritten_name and not has_paths:
                passthrough_args = {k: v for k, v in args.items() if k not in ("prim_paths", "keep_paths")}
                print(f"[CERNToolModifier] rewriting {name} -> {rewritten_name} based on current-selection reference")
                return rewritten_name, passthrough_args

        return name, args

    def _maybe_seed_selection_for_relational_followup(self, network, name: str, result: dict):
        if name not in ("cern.resolve.document_number", "cern.resolve.targets"):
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
                    if any(kw in lower for kw in self.SCENE_OP_KEYWORDS):
                        return False
                    if any(kw in lower for kw in self.SELECT_KEYWORDS):
                        return True
        except Exception:
            pass
        return True

    def _make_select_reply(self, resolver_args: dict, selected_count: int, select_result: dict) -> str:
        ok = select_result.get("ok", False)
        id_value = resolver_args.get("document_number") or resolver_args.get("query") or "the requested element"

        if not ok:
            return f"I couldn't select {id_value} - the operation failed."
        if selected_count == 0:
            return f"No objects matching {id_value} were found in the scene."
        if selected_count == 1:
            return f"Selected 1 instance of {id_value}."
        return f"Selected {selected_count} instances of {id_value}."
    
    def _find_nested_resolver_result(self, args: dict):
        for value in args.values():
            if isinstance(value, dict) and value.get("__resolver_result__"):
                return value
        return None


    def _materialize_resolved_paths(self, args: dict):
        materialized = {}
        for k, v in args.items():
            if isinstance(v, dict) and v.get("__resolver_result__"):
                sub_result = v.get("result", {})
                materialized[k] = sub_result.get("affected_paths", [])
            else:
                materialized[k] = v
        return materialized

    def _resolve_nested_args(self, args):
        resolved = {}
        for k, v in args.items():
            if isinstance(v, dict) and "function_name" in v:
                fn_name = v.get("function_name", "")
                fn_args = v.get("args", [])
                id_key = None

                if fn_name == "cern.resolve.document_number":
                    id_key = "document_number"
                elif fn_name == "cern.resolve.targets":
                    id_key = "query"

                if id_key and fn_args and self._ops and self._ops.can_handle(fn_name):
                    call_args = {id_key: fn_args[0]}
                    print(f"[CERNToolModifier] resolving nested dict arg {k}: {fn_name}({call_args})")
                    sub_result = self._ops.dispatch(fn_name, call_args)

                    # Keep the full resolver result, not just affected_paths
                    resolved[k] = {
                        "__resolver_result__": True,
                        "function_name": fn_name,
                        "call_args": call_args,
                        "result": sub_result,
                    }
                else:
                    resolved[k] = v

            elif isinstance(v, str) and "cern.resolve." in v:
                found = False
                for fn_name, id_key in [
                    ("cern.resolve.document_number", "document_number"),
                    ("cern.resolve.targets", "query"),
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

                        resolved[k] = {
                            "__resolver_result__": True,
                            "function_name": fn_name,
                            "call_args": call_args,
                            "result": sub_result,
                        }
                        found = True
                        break

                if not found:
                    resolved[k] = v

            else:
                if isinstance(v, str):
                    stripped = v.strip()
                    if stripped.startswith("[") and stripped.endswith("]"):
                        try:
                            parsed_list = ast.literal_eval(stripped)
                            if isinstance(parsed_list, list):
                                resolved[k] = parsed_list
                                continue
                        except Exception:
                            pass

                resolved[k] = v

        return resolved
    
    def _extract_query_from_args(self, args: dict):
        for key in ("source_query", "query", "document_number"):
            value = args.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None


    def _build_narrowing_text(self, args: dict, result: dict) -> str:
        query = self._extract_query_from_args(args) or result.get("query") or "that query"
        hints = result.get("narrowing_hints") or []

        base = (
            f"I found many matches for '{query}'. "
            f"Please be more specific, for example by type, sector, or parent assembly."
        )

        if hints:
            return base + " " + " ".join(hints[:3]) + "."
        return base

    def _process_result(self, network, node, name: str, args: dict, result: dict):

        print("[CERNToolModifier] _process_result classification:", result.get("classification"), "clarification_text:", result.get("clarification_text"))
        next_step = result.get("next_step", "")
        affected_paths = result.get("affected_paths", [])

        will_short_circuit = (
            next_step.startswith("Call cern.scene.select")
            and affected_paths
            and self._ops
            and self._user_intent_is_select_only(network)
        )

        self._short_circuit_fired = True

        if will_short_circuit:
            print(f"[CERNToolModifier] short-circuit select for {len(affected_paths)} path(s)")
            select_result = self._ops.dispatch("cern.scene.select", {"prim_paths": affected_paths})
            selected_count = len(select_result.get("affected_paths") or [])
            reply_text = self._make_select_reply(args, selected_count, select_result)
            self._set_node_reply(node, reply_text, network)
            return

        ok = result.get("ok", False)
        meta = result.get("meta", {})
        warnings = result.get("warnings", [])
        affected = result.get("affected_paths", [])
        touched = meta.get("touched_count") or len(affected)
        error_text = "; ".join(warnings) if warnings else meta.get("error") or meta.get("reason") or "unknown error"

        classification = result.get("classification")

        if classification in ("broad", "ambiguous", "weak_match"):
            self._store_pending_resolution(args, result)

        if classification == "broad" or result.get("broad_query"):
            reply_text = self._build_narrowing_text(args, result)

        elif classification == "ambiguous":
            reply_text = result.get("clarification_text") or "I found several plausible matches. Which one did you mean?"

        elif classification == "weak_match":
            reply_text = result.get("clarification_text") or "Did you mean a more specific object?"

        elif result.get("requires_clarification"):
            reply_text = result.get("clarification_text") or "I’m not sure which object you mean."

        elif not ok or warnings:
            reply_text = f"The operation could not be completed: {error_text}."

        elif name == "cern.scene.hide_except":
            target = self._extract_query_from_args(args) or "the requested objects"
            reply_text = f"Done — I selected and isolated {target}."

        elif name == "cern.scene.ghost_except":
            target = self._extract_query_from_args(args) or "the requested objects"
            reply_text = f"Done — I highlighted {target} and preserved the surrounding context."

        elif name == "cern.scene.select":
            target = self._extract_query_from_args(args)
            if target:
                reply_text = f"Done — I selected {target}."
            elif isinstance(touched, int) and touched > 0:
                reply_text = f"Done — I selected {touched} object(s)."
            else:
                reply_text = "Done — selection updated."

        elif isinstance(touched, int) and touched > 0:
            reply_text = f"Done — visibility updated for {touched} object(s)."

        elif affected:
            reply_text = f"Done — applied to {len(affected)} object(s)."

        else:
            reply_text = "Done."

        process_summary = self._build_process_summary(name, args, result)

        try:
            node.metadata["process_summary"] = process_summary
        except Exception:
            pass

        if classification == "clear" or classification is None:
            if not result.get("requires_clarification"):
                self._clear_pending_resolution()

        self._set_node_reply(node, reply_text, network)

    def _process_structured_tool_call(self, network: RunnableNetwork, node: RunnableNode, tool_call: dict):
        name = tool_call.get("name")
        args = tool_call.get("args", {}) or {}

        args = self._resolve_nested_args(args)

        nested = self._find_nested_resolver_result(args)
        if nested:
            sub_result = nested.get("result", {})
            classification = sub_result.get("classification")
            requires_clarification = sub_result.get("requires_clarification", False)

            print(
                "[CERNToolModifier] nested resolver:",
                {
                    "function": nested.get("function_name"),
                    "call_args": nested.get("call_args"),
                    "classification": classification,
                    "requires_clarification": requires_clarification,
                    "clarification_text": sub_result.get("clarification_text"),
                    "count": len(sub_result.get("affected_paths") or []),
                }
            )

            # If resolver says not clear, do not execute the scene tool
            if classification in ("broad", "ambiguous", "weak_match") or requires_clarification:
                print(f"[CERNToolModifier] stopping execution due to resolver classification: {classification}")
                self._process_result(network, node, nested.get("function_name"), nested.get("call_args", {}), sub_result)
                return

        args = self._materialize_resolved_paths(args)
        name, args = self._rewrite_tool_call_for_context(network, name, args)

        print(f"[CERNToolModifier] structured dispatch: {name}({args})")

        if self._ops and self._ops.can_handle(name):
            result = self._ops.dispatch(name, args)
            self._maybe_seed_selection_for_relational_followup(network, name, result)
        else:
            result = {
                "ok": False,
                "affected_paths": [],
                "warnings": [f"Unknown tool: {name}"],
                "meta": {"tool": name},
            }

        self._process_result(network, node, name, args, result)

    def _process_fallback_tool_call(self, network: RunnableNetwork, node: RunnableNode, parsed: dict):
        name = parsed.get("name")
        args = parsed.get("arguments", {}) or {}

        args = self._resolve_nested_args(args)

        nested = self._find_nested_resolver_result(args)
        if nested:
            sub_result = nested.get("result", {})
            classification = sub_result.get("classification")
            requires_clarification = sub_result.get("requires_clarification", False)

            print(
                "[CERNToolModifier] nested resolver:",
                {
                    "function": nested.get("function_name"),
                    "call_args": nested.get("call_args"),
                    "classification": classification,
                    "requires_clarification": requires_clarification,
                    "clarification_text": sub_result.get("clarification_text"),
                    "count": len(sub_result.get("affected_paths") or []),
                }
            )

            if classification in ("broad", "ambiguous", "weak_match") or requires_clarification:
                print(f"[CERNToolModifier] stopping fallback execution due to resolver classification: {classification}")
                self._process_result(network, node, nested.get("function_name"), nested.get("call_args", {}), sub_result)
                return

        args = self._materialize_resolved_paths(args)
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
                "meta": {"tool": name},
            }

        self._process_result(network, node, name, args, result)

    def _try_parse_tool_call_from_text(self, content):
        if not content:
            return None

        if isinstance(content, list):
            try:
                content = " ".join(str(x) for x in content)
            except Exception:
                content = str(content)

        text = str(content).strip()

        fence_match = re.search(r"```(?:\w+)?\s*(.*?)\s*```", text, re.DOTALL | re.IGNORECASE)
        if fence_match:
            text = fence_match.group(1).strip()

        if text.startswith("TOOL_RESULT:"):
            text = text[len("TOOL_RESULT:"):].strip()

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
                block = m.group(0)
                try:
                    obj = json.loads(block)
                except Exception:
                    try:
                        obj = ast.literal_eval(block)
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
    
    def _store_pending_resolution(self, args: dict, result: dict):
        classification = result.get("classification")
        if classification not in ("broad", "ambiguous", "weak_match"):
            return

        self._pending_resolution = {
            "classification": classification,
            "query": self._extract_query_from_args(args) or result.get("query"),
            "affected_paths": result.get("affected_paths", []) or [],
            "candidate_groups": result.get("candidate_groups", []) or [],
            "results": result.get("results", []) or [],
            "clarification_text": result.get("clarification_text"),
            "narrowing_hints": result.get("narrowing_hints", []) or [],
        }

        print("[CERNToolModifier] stored pending resolution:", {
            "classification": self._pending_resolution["classification"],
            "query": self._pending_resolution["query"],
            "count": len(self._pending_resolution["affected_paths"]),
        })


    def _clear_pending_resolution(self):
        self._pending_resolution = None


    def _match_pending_followup(self, user_text: str):
        text = (user_text or "").strip().lower()

        if not self._pending_resolution:
            return None

        select_all_phrases = {
            "select all of them",
            "select them",
            "select all",
            "all of them",
            "all of those",
            "those",
            "them",
        }

        hide_all_phrases = {
            "hide them",
            "hide all of them",
            "show only them",
            "isolate them",
            "show only those",
            "isolate those",
        }

        if text in select_all_phrases:
            return {
                "tool_name": "cern.scene.select",
                "tool_args": {"prim_paths": self._pending_resolution.get("affected_paths", [])},
                "reply_text": f"Done — I selected all matches for '{self._pending_resolution.get('query') or 'the previous query'}'.",
            }

        if text in hide_all_phrases:
            return {
                "tool_name": "cern.scene.hide_except",
                "tool_args": {
                    "keep_paths": self._pending_resolution.get("affected_paths", []),
                    "root_path": None,
                    "source_query": self._pending_resolution.get("query"),
                },
                "reply_text": f"Done — I selected and isolated all matches for '{self._pending_resolution.get('query') or 'the previous query'}'.",
            }

        return None


    def _maybe_handle_pending_followup(self, network, node) -> bool:
        if not self._ops or not self._pending_resolution:
            return False

        user_text = self._get_latest_user_text(network)
        followup = self._match_pending_followup(user_text)
        if not followup:
            return False

        tool_name = followup["tool_name"]
        tool_args = followup["tool_args"]

        print(f"[CERNToolModifier] pending follow-up dispatch: {tool_name}({tool_args})")

        result = self._ops.dispatch(tool_name, tool_args)
        warnings = result.get("warnings") or []
        ok = result.get("ok", False)

        if not ok or warnings:
            detail = "; ".join(warnings) if warnings else "unknown error"
            reply_text = f"The operation could not be completed: {detail}."
        else:
            reply_text = followup["reply_text"]

        self._short_circuit_fired = True
        self._set_node_reply(node, reply_text, network)
        self._clear_pending_resolution()
        return True
    
    def _set_wrapper_reply(self, network: RunnableNetwork, node: RunnableNode, reply_text: str):
        try:
            parents = network.get_parents(node) or []
        except Exception:
            parents = []

        for parent in parents:
            # Skip non-wrapper/internal parents if needed
            if parent is None or not hasattr(parent, "outputs"):
                continue

            outputs = getattr(parent, "outputs", None)
            if outputs is None:
                continue

            if hasattr(outputs, "content"):
                outputs.content = reply_text
            if hasattr(outputs, "tool_calls"):
                outputs.tool_calls = []
            if hasattr(outputs, "raw_content"):
                outputs.raw_content = reply_text
            if hasattr(outputs, "text"):
                outputs.text = reply_text

            parent.invoked = True
            print(f"[CERNToolModifier] pushed final reply to parent wrapper: {reply_text}")
            break

    def _build_process_summary(self, name: str, args: dict, result: dict) -> str:
        target = self._extract_query_from_args(args) or "requested objects"

        classification = result.get("classification")

        if classification == "broad":
            query = self._extract_query_from_args(args) or result.get("query") or "that query"
            count = len(result.get("affected_paths") or [])
            return (
                f"Resolved query: {query}\n"
                f"Classification: broad\n"
                f"Matched objects: {count}\n"
                f"Action: stopped and asked user to narrow the query"
            )

        if classification == "ambiguous":
            query = self._extract_query_from_args(args) or result.get("query") or "that query"
            return (
                f"Resolved query: {query}\n"
                f"Classification: ambiguous\n"
                f"Action: stopped and asked user to choose between plausible matches"
            )

        if classification == "weak_match":
            query = self._extract_query_from_args(args) or result.get("query") or "that query"
            return (
                f"Resolved query: {query}\n"
                f"Classification: weak match\n"
                f"Action: stopped and asked user to confirm the intended target"
            )

        if name == "cern.scene.hide_except":
            return (
                f"Resolved target: {target}\n"
                f"Applied action: select target set\n"
                f"Applied action: hide everything else"
            )

        if name == "cern.scene.ghost_except":
            return (
                f"Resolved target: {target}\n"
                f"Applied action: select target set\n"
                f"Applied action: ghost everything else"
            )

        if name == "cern.scene.select":
            affected = len(result.get('affected_paths') or [])
            return (
                f"Resolved target: {target}\n"
                f"Applied action: select\n"
                f"Affected objects: {affected}"
            )

        affected = len(result.get("affected_paths") or [])
        return (
            f"Tool: {name}\n"
            f"Affected objects: {affected}"
        )
