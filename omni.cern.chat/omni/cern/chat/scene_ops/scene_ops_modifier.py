from __future__ import annotations

import ast
import json
import re
from datetime import datetime
from unittest import result
import time

from lc_agent import NetworkModifier
from lc_agent.runnable_network import RunnableNetwork
from lc_agent.runnable_node import RunnableNode
from .intent_classifier import IntentClassifier, OperationType, ScopeType
from .conversation_context import PendingResolution
from .conversation_context import get_conversation_context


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

    def __init__(self, ops_api, owner_node=None, llm=None):
        super().__init__()
        self._ops = ops_api
        self._owner_node = owner_node
        self._short_circuit_fired = False
        self._pending_resolution = None
        self._intent_classifier = IntentClassifier(llm) if llm else None

        print(f"[CERNToolModifier.__init__] llm passed? {llm is not None}")
        print(f"[CERNToolModifier.__init__] classifier created? {self._intent_classifier is not None}")

    async def on_post_invoke_async(self, network: RunnableNetwork, node: RunnableNode):
        if not node.invoked:
            return
        if not hasattr(node, "outputs") or node.outputs is None:
            return
        if not hasattr(node.outputs, "content"):
            return
        
        t0 = time.perf_counter()
        print(f"[TIMING] on_post_invoke_async:start user={self._get_latest_user_text(network)!r}")

        children = network.get_children(node)
        if children:
            print(f"[CERNToolModifier] node already has {len(children)} child(ren) - continuing anyway")

        print(f"[TIMING] after children check: {time.perf_counter() - t0:.3f}s")

        t_pending = time.perf_counter()
        handled_pending = self._maybe_handle_pending_followup(network, node)
        print(f"[TIMING] pending_followup took {time.perf_counter() - t_pending:.3f}s handled={handled_pending}")
        if handled_pending:
            print(f"[TIMING] TOTAL handled by pending_followup: {time.perf_counter() - t0:.3f}s")
            return

        if self._short_circuit_fired:
            print("[CERNToolModifier] short-circuit lock active - suppressing further dispatch")
            return
        
        print(f"[TIMING] after short_circuit check: {time.perf_counter() - t0:.3f}s")
        
        print(f"[pending-followup] pending={self._get_pending_resolution()}")
        print(f"[pending-followup] short_circuit={self._short_circuit_fired}")

        user_text = self._get_latest_user_text(network).strip().lower().rstrip(".")

        t_direct = time.perf_counter()
        print(f"[TIMING] direct command stage took {time.perf_counter() - t_direct:.3f}s")

        direct_tool = self.DIRECT_COMMANDS.get(user_text)
        if direct_tool and self._ops:
            tool_name, tool_args = direct_tool
            print(f"[CERNToolModifier] direct dispatch: {tool_name}({tool_args})")
            result = self._ops.dispatch(tool_name, tool_args)
            ok = result.get("ok", False)
            warnings = result.get("warnings") or []
            meta = result.get("meta") or {}

            if not ok or warnings:
                user_message = meta.get("user_message")
                if user_message:
                    reply_text = user_message
                else:
                    detail = "; ".join(warnings) if warnings else meta.get("error") or "unknown error"
                    reply_text = f"Couldn't complete: {detail}."
            else:
                reply_text = result.get("message") or "Done."

            self._short_circuit_fired = True
            self._set_node_reply(node, reply_text, network)

            print(f"[TIMING] TOTAL handled by direct dispatch: {time.perf_counter() - t0:.3f}s")
            return
        
        handled_count = self._maybe_handle_count_query(network, node)
        if handled_count:
            print(f"[TIMING] TOTAL handled by count query: {time.perf_counter() - t0:.3f}s")
            return

        t_tools = time.perf_counter()
        tool_calls = getattr(node.outputs, "tool_calls", None) or []
        print(f"[TIMING] tool_calls inspection took {time.perf_counter() - t_tools:.3f}s count={len(tool_calls)}")
        if tool_calls:
            print(f"[structured-tool-call] bypassing semantic path: {tool_calls}")
            t_dispatch = time.perf_counter()
            self._process_structured_tool_call(network, node, tool_calls[0])
            print(f"[TIMING] structured tool dispatch took {time.perf_counter() - t_dispatch:.3f}s")
            print(f"[TIMING] TOTAL handled by structured tool path: {time.perf_counter() - t0:.3f}s")
            return

        # Only use the separate semantic classifier if the main model did not emit a tool call.
        t_sem = time.perf_counter()
        handled_semantic = self._maybe_handle_semantic_intent(network, node)
        print(f"[TIMING] semantic_intent took {time.perf_counter() - t_sem:.3f}s handled={handled_semantic}")
        if handled_semantic:
            print(f"[TIMING] TOTAL handled by semantic_intent: {time.perf_counter() - t0:.3f}s")
            return

        t_implicit = time.perf_counter()
        handled_implicit = self._maybe_handle_implicit_user_intent(network, node)
        print(f"[TIMING] implicit_intent took {time.perf_counter() - t_implicit:.3f}s handled={handled_implicit}")
        print(f"[TIMING] TOTAL on_post_invoke_async end: {time.perf_counter() - t0:.3f}s")
        if handled_implicit:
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
    
    def _looks_like_help_request(self, text: str) -> bool:
        t = (text or "").strip().lower()
        if not t:
            return False

        help_patterns = [
            r"^help$",
            r"^help me$",
            r"^can you help(?: me)?$",
            r"^i need help$",
            r"^what can you do$",
            r"^what do you do$",
            r"^how can you help(?: me)?$",
        ]
        return any(re.match(pattern, t) for pattern in help_patterns)


    def _should_block_scene_execution(self, text: str) -> bool:
        t = (text or "").strip().lower()

        if self._looks_like_help_request(t):
            return True

        # Optional: block very short vague prompts that contain no scene-op intent
        if len(t.split()) <= 3:
            has_scene_keyword = any(kw in t for kw in self.SCENE_OP_KEYWORDS)
            has_select_keyword = any(kw in t for kw in self.SELECT_KEYWORDS)
            has_direct_command = t in self.DIRECT_COMMANDS
            if not has_scene_keyword and not has_select_keyword and not has_direct_command:
                return True

        return False


    def _non_actionable_reply(self, text: str) -> str:
        t = (text or "").strip().lower()

        if self._looks_like_help_request(t):
            return (
                "I can help with scene actions like selecting objects, hiding or isolating parts, "
                "ghosting context, focusing the view, and showing parent assemblies. "
                "Try a more specific request."
            )

        return "Please try a more specific request."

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
    
    def _execute_semantic_intent(self, network, node, intent) -> bool:
        query = intent.target_description

        lowered_query = (intent.target_description or "").strip().lower()
        selection_like = (
            intent.scope == ScopeType.SELECTED
            or lowered_query in {
                "selected",
                "the selected",
                "selected object",
                "selected objects",
                "current selection",
                "what i selected",
                "what i've selected",
                "what i have selected",
                "my selection",
                "these",
                "this selection",
            }
        )

        if selection_like:
            if intent.operation == OperationType.HIDE_EXCEPT:
                self._process_result(
                    network, node, "cern.scene.hide_except_selected", {},
                    self._ops.dispatch("cern.scene.hide_except_selected", {})
                )
                return True

            if intent.operation == OperationType.GHOST_EXCEPT:
                self._process_result(
                    network, node, "cern.scene.ghost_except_selected", {},
                    self._ops.dispatch("cern.scene.ghost_except_selected", {})
                )
                return True

            if intent.operation == OperationType.FOCUS:
                self._process_result(
                    network, node, "cern.scene.focus_selected", {},
                    self._ops.dispatch("cern.scene.focus_selected", {})
                )
                return True

        if not query:
            reply = intent.clarification_question or "What object or group do you want me to act on?"
            self._short_circuit_fired = True
            self._set_node_reply(node, reply, network)
            return True

        if intent.operation == OperationType.SELECT:
            parsed = {
                "name": "cern.scene.select",
                "arguments": {
                    "prim_paths": {
                        "function_name": "cern.resolve.targets",
                        "args": [query],
                    }
                },
            }
            self._process_fallback_tool_call(network, node, parsed)
            return True

        if intent.operation == OperationType.HIDE_EXCEPT:
            parsed = {
                "name": "cern.scene.hide_except",
                "arguments": {
                    "keep_paths": {
                        "function_name": "cern.resolve.targets",
                        "args": [query],
                    },
                    "source_query": query,
                },
            }
            self._process_fallback_tool_call(network, node, parsed)
            return True

        if intent.operation == OperationType.GHOST_EXCEPT:
            parsed = {
                "name": "cern.scene.ghost_except",
                "arguments": {
                    "keep_paths": {
                        "function_name": "cern.resolve.targets",
                        "args": [query],
                    },
                    "source_query": query,
                },
            }
            self._process_fallback_tool_call(network, node, parsed)
            return True

        if intent.operation == OperationType.FOCUS:
            parsed = {
                "name": "cern.scene.focus_on",
                "arguments": {
                    "prim_paths": {
                        "function_name": "cern.resolve.targets",
                        "args": [query],
                    },
                    "source_query": query,
                },
            }
            self._process_fallback_tool_call(network, node, parsed)
            return True

        if intent.operation == OperationType.SEARCH:
            if self._ops and self._ops.can_handle("cern.scene.search_text"):
                result = self._ops.dispatch("cern.scene.search_text", {"query": query})
                self._process_search_result(network, node, {"query": query}, result)
                return True

        if intent.operation == OperationType.NEARBY:
            if self._ops and self._ops.can_handle("cern.spatial.objects_near"):
                # Try to resolve the target to a prim path first
                resolved = self._ops.dispatch("cern.resolve.targets", {"query": query}) if query else {}
                paths = resolved.get("affected_paths", [])
                ref_path = paths[0] if paths else None
                if not ref_path:
                    # Fall back to current selection
                    sel_result = self._ops.dispatch("cern.scene.selection.current", {})
                    sel = sel_result.get("paths", []) if sel_result.get("ok") else []
                    ref_path = sel[0] if sel else None
                if ref_path:
                    result = self._ops.dispatch("cern.spatial.objects_near", {"prim_path": ref_path})
                    self._process_spatial_result(network, node, "cern.spatial.objects_near", {"prim_path": ref_path}, result)
                    return True

        if intent.operation == OperationType.ADJACENT:
            if self._ops and self._ops.can_handle("cern.spatial.adjacent"):
                resolved = self._ops.dispatch("cern.resolve.targets", {"query": query}) if query else {}
                paths = resolved.get("affected_paths", [])
                ref_path = paths[0] if paths else None
                if not ref_path:
                    sel_result = self._ops.dispatch("cern.scene.selection.current", {})
                    sel = sel_result.get("paths", []) if sel_result.get("ok") else []
                    ref_path = sel[0] if sel else None
                if ref_path:
                    result = self._ops.dispatch("cern.spatial.adjacent", {"prim_path": ref_path})
                    self._process_spatial_result(network, node, "cern.spatial.adjacent", {"prim_path": ref_path}, result)
                    return True

        return False
    
    def _maybe_handle_semantic_intent(self, network, node) -> bool:

        # Fallback only: if the main model already produced a tool call,
        # do not spend another LLM round-trip on semantic classification.
        tool_calls = getattr(node.outputs, "tool_calls", None) or []
        if tool_calls:
            return False

        print(f"[semantic-intent] entered for: {self._get_latest_user_text(network)!r}")
        t_sem = time.perf_counter()
        print(f"[TIMING] _maybe_handle_semantic_intent:start")

        if not self._ops:
            return False

        user_text = self._get_latest_user_text(network).strip()
        if not user_text:
            return False

        if self._should_block_scene_execution(user_text):
            return False

        # Fast deterministic routing for selection-context references.
        # This must happen before semantic classification so phrases like
        # "the selected" never get sent to cern.resolve.targets.
        if self._user_refers_to_current_selection(network):
            lowered = user_text.lower()

            if self._user_requests_parent_assembly_scope(network):
                if any(kw in lowered for kw in ("hide", "show only", "isolate", "only")):
                    result = self._ops.dispatch("cern.scene.hide_except_parent_of_selected", {})
                elif "ghost" in lowered:
                    result = self._ops.dispatch("cern.scene.ghost_except_parent_of_selected", {})
                elif any(kw in lowered for kw in ("focus", "zoom", "frame", "center", "look at", "go to")):
                    result = self._ops.dispatch("cern.scene.focus_selected", {})
                else:
                    return False

                self._process_result(network, node, "selection_context_parent", {}, result)
                print(f"[TIMING] _maybe_handle_semantic_intent:end total={time.perf_counter() - t_sem:.3f}s")
                return True

            if any(kw in lowered for kw in ("hide", "show only", "isolate", "only")):
                result = self._ops.dispatch("cern.scene.hide_except_selected", {})
                self._process_result(network, node, "cern.scene.hide_except_selected", {}, result)
                print(f"[TIMING] _maybe_handle_semantic_intent:end total={time.perf_counter() - t_sem:.3f}s")
                return True

            if "ghost" in lowered:
                result = self._ops.dispatch("cern.scene.ghost_except_selected", {})
                self._process_result(network, node, "cern.scene.ghost_except_selected", {}, result)
                print(f"[TIMING] _maybe_handle_semantic_intent:end total={time.perf_counter() - t_sem:.3f}s")
                return True

            if any(kw in lowered for kw in ("focus", "zoom", "frame", "center", "look at", "go to")):
                result = self._ops.dispatch("cern.scene.focus_selected", {})
                self._process_result(network, node, "cern.scene.focus_selected", {}, result)
                print(f"[TIMING] _maybe_handle_semantic_intent:end total={time.perf_counter() - t_sem:.3f}s")
                return True

        if not self._intent_classifier:
            return False

        t_cls = time.perf_counter()
        intent = self._intent_classifier.classify(user_text)
        print(f"[TIMING] intent_classifier.classify took {time.perf_counter() - t_cls:.3f}s intent={intent}")

        print(
            f"[semantic-intent] text={user_text!r} "
            f"op={intent.operation} conf={intent.confidence:.2f} "
            f"target={intent.target_description!r}"
        )

        if intent.confidence >= 0.7:
            print(f"[semantic-intent] executing via semantic path: {intent.operation}")
            return self._execute_semantic_intent(network, node, intent)

        if 0.4 <= intent.confidence < 0.7:
            reply = intent.clarification_question or "Could you clarify what you want to do?"
            self._short_circuit_fired = True
            self._set_node_reply(node, reply, network)
            print(f"[implicit-intent] fallback heuristic path for: {user_text!r}")
            return True

        return False

    def _rewrite_tool_call_for_context(self, network, name: str, args: dict):
        path_arg_by_tool = {
            "cern.scene.select": "prim_paths",
            "cern.scene.focus_on": "prim_paths",
            "cern.scene.hide_except": "keep_paths",
            "cern.scene.ghost_except": "keep_paths",
        }
        required_arg = path_arg_by_tool.get(name, "keep_paths")
        value = args.get(required_arg)
        has_paths = isinstance(value, list) and len(value) > 0

        pending = self._get_pending_resolution()
        pending_paths = (pending.affected_paths or []) if pending else []
        latest_user_text = (self._get_latest_user_text(network) or "").lower()
        pronoun_like = any(token in latest_user_text for token in ("them", "those", "these", "the objects", "the object"))

        if not has_paths and pending_paths and pronoun_like and name in path_arg_by_tool:
            injected_args = dict(args)
            injected_args[required_arg] = pending_paths
            if required_arg == "keep_paths":
                injected_args.setdefault("source_query", pending.query or "the previous results")
            print(f"[CERNToolModifier] injecting pending paths into {name} based on follow-up reference")
            return name, injected_args

        if self._user_requests_parent_assembly_scope(network):
            if name in (
                "cern.selection.get_parent_paths",
                "cern.scene.selection.parents",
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
            if name in ("cern.selection.get_current", "cern.scene.selection.current"):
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

    def _resolve_nested_args(self, args, tool_name=None):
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
                    if fn_name == "cern.resolve.targets":
                        action_intent = self._resolver_action_intent_for_tool(tool_name)
                        if action_intent:
                            call_args["action_intent"] = action_intent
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
                        if fn_name == "cern.resolve.targets":
                            action_intent = self._resolver_action_intent_for_tool(tool_name)
                            if action_intent:
                                call_args["action_intent"] = action_intent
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

    def _resolver_action_intent_for_tool(self, tool_name: str | None) -> str | None:
        mapping = {
            "cern.scene.select": "select",
            "cern.scene.hide_except": "hide_except",
            "cern.scene.ghost_except": "ghost_except",
            "cern.scene.focus_on": "focus",
            "cern.search.text": "search",
            "cern.scene.search_text": "search",
        }
        return mapping.get(tool_name or "")

    def _build_narrowing_text(self, args: dict, result: dict) -> str:
        query = self._extract_query_from_args(args) or result.get("query") or "that query"
        hints = result.get("narrowing_hints") or []
        count = result.get("match_count") or len(result.get("affected_paths") or [])
        classification = result.get("classification")

        if classification == "broad_actionable":
            base = (
                f"I found {count} matches for '{query}' and applied the action to all of them. "
            )
        else:
            base = (
                f"I found {count} matches for '{query}'. "
                f"Do you want me to apply this to all of them, or you prefer to be more specific?"
            )

        if hints:
            return base + " " + " ".join(hints[:3]) + "."
        return base

    def _task_label(self, result: dict) -> str:
        task = result.get("task") or {}
        task_id = result.get("task_id") or task.get("ID") or "the task"
        task_name = (task.get("NAME") or "").strip()
        if task_name:
            return f"{task_name} ({task_id})"
        return str(task_id)

    def _format_object_names_from_paths(self, paths: list[str], limit: int = 5) -> str:
        names = []
        seen = set()
        for path in paths or []:
            value = str(path or "").strip()
            if not value:
                continue
            name = value.rsplit("/", 1)[-1] or value
            if name in seen:
                continue
            seen.add(name)
            names.append(name)

        if not names:
            return ""
        if len(names) <= limit:
            return ", ".join(names)
        preview = ", ".join(names[:limit])
        return f"{preview}, and {len(names) - limit} more"

    def _process_task_result(self, network, node, name: str, args: dict, result: dict) -> bool:
        if name not in {
            "cern.task.search",
            "cern.task.get",
            "cern.task.resolve_targets",
            "cern.task.select",
            "cern.task.focus",
        }:
            return False

        self._short_circuit_fired = True
        ok = result.get("ok", False)
        warnings = result.get("warnings") or []
        error = result.get("error") or "; ".join(warnings)

        if name == "cern.task.search":
            query = args.get("query") or result.get("query") or "your query"
            tasks = result.get("tasks") or []
            count = result.get("count", len(tasks))
            if count == 0:
                reply_text = f"I couldn't find any tasks matching '{query}'."
            elif count == 1:
                task = tasks[0]
                reply_text = f"I found 1 task matching '{query}': {(task.get('NAME') or task.get('ID') or 'Unnamed task')} ({task.get('ID') or 'no id'})."
            else:
                preview = ", ".join(
                    f"{(t.get('NAME') or t.get('ID') or 'Unnamed task')} ({t.get('ID') or 'no id'})"
                    for t in tasks[:5]
                )
                reply_text = f"I found {count} tasks matching '{query}': {preview}."
            self._set_node_reply(node, reply_text, network)
            return True

        if not ok:
            reply_text = error or "I couldn't complete the task lookup."
            self._set_node_reply(node, reply_text, network)
            return True

        label = self._task_label(result)

        if name == "cern.task.get":
            task = result.get("task") or {}
            target_keys = [
                key for key in task.keys()
                if str(key).startswith("TARGET_") or key in {"DOCUMENT_NUMBER", "LAYOUT_NAME", "ELEMENT_LAYOUT_NAME", "PRIM_NAME", "QUERY"}
            ]
            if target_keys:
                reply_text = f"I found task {label}. It already contains {len(target_keys)} target-related column(s), so it can be linked to scene objects."
            else:
                reply_text = f"I found task {label}, but it does not contain any target columns yet."
            self._set_node_reply(node, reply_text, network)
            return True

        if name == "cern.task.resolve_targets":
            count = result.get("count", len(result.get("affected_paths") or []))
            if count > 0:
                # Preserve the resolved task objects so follow-ups like
                # "select them" or "focus on them" can act on the same set.
                pending_result = dict(result)
                pending_result.setdefault("query", label)
                pending_result.setdefault("requested_action", "cern.scene.select")
                self._store_pending_resolution(name, args, pending_result)
                object_names = self._format_object_names_from_paths(result.get("affected_paths") or [])
                if object_names:
                    reply_text = f"Found these {count} objects related to that task: {object_names}."
                else:
                    reply_text = f"I resolved {count} scene object(s) for task {label}."
            else:
                reply_text = error or f"I couldn't resolve any scene objects for task {label}."
            self._set_node_reply(node, reply_text, network)
            return True

        if name == "cern.task.select":
            count = len(result.get("affected_paths") or [])
            reply_text = f"Done - I selected {count} object(s) referenced by task {label}." if count > 0 else (error or f"I couldn't select any objects for task {label}.")
            self._set_node_reply(node, reply_text, network)
            return True

        if name == "cern.task.focus":
            count = len(result.get("affected_paths") or [])
            reply_text = f"Done - I focused on {count} object(s) referenced by task {label}." if count > 0 else (error or f"I couldn't focus on any objects for task {label}.")
            self._set_node_reply(node, reply_text, network)
            return True

        return False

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

        if self._process_task_result(network, node, name, args, result):
            return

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

        if classification in ("broad_confirm", "ambiguous", "weak_match"):
            self._store_pending_resolution(name, args, result)

        if classification == "broad_actionable":
            count = result.get("match_count") or len(result.get("affected_paths") or [])
            query = self._extract_query_from_args(args) or result.get("query") or "the requested objects"

            if name == "cern.scene.select":
                reply_text = f"Done - I selected {count} matches for '{query}'."
            elif name == "cern.scene.hide_except":
                reply_text = f"Done - I isolated {count} matches for '{query}'."
            elif name == "cern.scene.ghost_except":
                reply_text = f"Done - I highlighted {count} matches for '{query}' and preserved the surrounding context."
            elif name == "cern.scene.focus_on":
                reply_text = f"Done - I focused on {count} matches for '{query}'."
            else:
                reply_text = f"Done - I applied the action to {count} matches for '{query}'."

        elif classification == "broad_confirm" or (result.get("broad_query") and result.get("requires_clarification")):
            reply_text = self._build_narrowing_text(args, result)

        elif classification == "ambiguous":
            reply_text = result.get("clarification_text") or "I found several plausible matches. Which one did you mean?"

        elif classification == "weak_match":
            reply_text = result.get("clarification_text") or "Did you mean a more specific object?"

        elif result.get("requires_clarification"):
            reply_text = result.get("clarification_text") or "I'm not sure which object you mean."

        elif not ok or warnings:
            user_message = meta.get("user_message")
            if user_message:
                reply_text = user_message
            else:
                reply_text = f"The operation could not be completed: {error_text}."

        elif name == "cern.scene.hide_except":
            target = self._extract_query_from_args(args) or "the requested objects"
            reply_text = f"Done - I selected and isolated {target}."

        elif name == "cern.scene.ghost_except":
            target = self._extract_query_from_args(args) or "the requested objects"
            reply_text = f"Done - I highlighted {target} and preserved the surrounding context."

        elif name == "cern.scene.select":
            target = self._extract_query_from_args(args)
            if not affected and not touched:
                if target:
                    reply_text = f"I couldn't find any objects matching '{target}'."
                else:
                    reply_text = "I couldn't find any matching objects to select."
            elif target:
                reply_text = f"Done - I selected {target}."
            elif isinstance(touched, int) and touched > 0:
                reply_text = f"Done - I selected {touched} object(s)."
            else:
                reply_text = "Done - selection updated."

        elif isinstance(touched, int) and touched > 0:
            reply_text = f"Done - visibility updated for {touched} object(s)."

        elif affected:
            reply_text = f"Done - applied to {len(affected)} object(s)."

        else:
            reply_text = "Done."

        process_summary = self._build_process_summary(name, args, result)

        try:
            node.metadata["process_summary"] = process_summary
        except Exception:
            pass

        if classification in ("clear", "broad_actionable") or classification is None:
            if not result.get("requires_clarification"):
                self._clear_pending_resolution()

        self._set_node_reply(node, reply_text, network)

    def _process_search_result(self, network, node, args: dict, result: dict):
        self._short_circuit_fired = True

        query = self._extract_query_from_args(args) or result.get("query") or "your query"
        count = result.get("count", len(result.get("results", [])))
        classification = result.get("classification")
        candidate_groups = result.get("candidate_groups", [])
        count_only = args.get("emit_event") is False
        affected_paths = result.get("affected_paths") or []

        if result.get("ok") and count > 0 and affected_paths:
            pending_result = dict(result)
            pending_result.setdefault("query", query)
            pending_result.setdefault("requested_action", "cern.scene.select")
            self._store_pending_resolution("cern.scene.search_text", args, pending_result)

        if not result.get("ok"):
            reply_text = f"I couldn't search for '{query}'."
        elif count == 0:
            suggestion = result.get("suggestion")
            if suggestion:
                reply_text = f"I couldn't find any matches for '{query}'. Did you mean \"{suggestion}\"?"
            else:
                reply_text = f"I couldn't find any matches for '{query}'."
        elif count_only:
            if count == 1:
                reply_text = f"There is 1 match for '{query}'."
            else:
                reply_text = f"There are {count} matches for '{query}'."
        elif count == 1:
            results = result.get("results", [])
            if results:
                item = results[0]
                name = item.get("definition") or item.get("document_number") or item.get("prim_path", "")
                reply_text = f"I found one match for '{query}': {name}. The tree view has been updated."
            else:
                reply_text = f"I found 1 match for '{query}'. The tree view has been updated."
        elif count <= 10:
            if candidate_groups:
                group_names = [g.get("label", "") for g in candidate_groups[:5] if g.get("label")]
                if group_names:
                    names_text = ", ".join(group_names)
                    reply_text = (
                        f"I found {count} matches for '{query}': {names_text}. "
                        f"The tree view has been updated to show them."
                    )
                else:
                    reply_text = f"I found {count} matches for '{query}'. The tree view has been updated to show them."
            else:
                reply_text = f"I found {count} matches for '{query}'. The tree view has been updated to show them."
        else:
            reply_text = (
                f"I found {count} matches for '{query}'. "
                f"The tree view has been updated to show them. "
                f"You can narrow the results by being more specific, or select items from the tree."
            )

        self._set_node_reply(node, reply_text, network)
        print(f"[CERNToolModifier] search reply: {reply_text}")

    def _process_spatial_result(self, network, node, name: str, args: dict, result: dict):
        """
        Handle spatial query results — format a friendly reply and optionally
        select/highlight the found objects.
        """
        self._short_circuit_fired = True

        if not result.get("ok"):
            error = result.get("error", "unknown error")
            reply_text = f"I couldn't run the spatial query: {error}."
            self._set_node_reply(node, reply_text, network)
            return

        count = result.get("count", 0)
        results = result.get("results", [])
        affected_paths = result.get("affected_paths", [])
        reference = result.get("reference", "")

        ref_name = reference.rsplit("/", 1)[-1] if reference else "the selected object"

        if name == "cern.spatial.objects_near":
            distance = args.get("expand_distance", 500)
            if count == 0:
                reply_text = f"I didn't find any objects within {distance:.0f}mm of {ref_name}."
            elif count == 1:
                obj_name = results[0].get("name", "one object")
                reply_text = f"I found 1 object near {ref_name}: {obj_name}."
            else:
                # List a few names
                names = [r.get("name", "?") for r in results[:5]]
                names_text = ", ".join(names)
                if count > 5:
                    names_text += f", and {count - 5} more"
                reply_text = f"I found {count} objects within {distance:.0f}mm of {ref_name}: {names_text}."

        elif name == "cern.spatial.adjacent":
            tolerance = args.get("tolerance", 50)
            if count == 0:
                reply_text = f"I didn't find any objects adjacent to {ref_name} (within {tolerance:.0f}mm)."
            else:
                names = [r.get("name", "?") for r in results[:5]]
                names_text = ", ".join(names)
                if count > 5:
                    names_text += f", and {count - 5} more"
                reply_text = f"I found {count} objects adjacent to {ref_name}: {names_text}."

        elif name == "cern.spatial.siblings":
            parent = result.get("parent", "")
            parent_name = parent.rsplit("/", 1)[-1] if parent else "the parent"
            if count == 0:
                reply_text = f"{ref_name} has no sibling objects under {parent_name}."
            else:
                names = [r.get("name", "?") for r in results[:5]]
                names_text = ", ".join(names)
                if count > 5:
                    names_text += f", and {count - 5} more"
                reply_text = f"{ref_name} has {count} siblings under {parent_name}: {names_text}."

        elif name == "cern.spatial.objects_in_box":
            if count == 0:
                reply_text = "I didn't find any objects in the specified region."
            else:
                reply_text = f"I found {count} objects in the specified region."

        else:
            reply_text = f"Spatial query returned {count} results."

        # Select the found objects so they're highlighted in the viewport
        if affected_paths:
            try:
                if self._ops and self._ops.can_handle("cern.scene.select"):
                    self._ops.dispatch("cern.scene.select", {"prim_paths": affected_paths[:50]})
            except Exception as e:
                print(f"[CERNToolModifier] failed to select spatial results: {e}")

        self._set_node_reply(node, reply_text, network)
        print(f"[CERNToolModifier] spatial reply: {reply_text}")

    def _process_structured_tool_call(self, network: RunnableNetwork, node: RunnableNode, tool_call: dict):
        t0 = time.perf_counter()
        print(f"[TIMING] _process_structured_tool_call:start tool_call={tool_call}")

        name = tool_call.get("name")
        args = tool_call.get("args", {}) or {}

        t_nested = time.perf_counter()
        args = self._resolve_nested_args(args, tool_name=name)
        print(f"[TIMING] nested arg resolution took {time.perf_counter() - t_nested:.3f}s")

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
            if classification in ("broad_confirm", "ambiguous", "weak_match") or (requires_clarification and classification != "broad_actionable"):
                print(f"[CERNToolModifier] stopping execution due to resolver classification: {classification}")
                resolver_args = dict(nested.get("call_args", {}))
                resolver_args["requested_action"] = name
                self._process_result(network, node, nested.get("function_name"), resolver_args, sub_result)
                return

        args = self._materialize_resolved_paths(args)
        name, args = self._rewrite_tool_call_for_context(network, name, args)

        print(f"[CERNToolModifier] structured dispatch: {name}({args})")

        if self._ops and self._ops.can_handle(name):
            t_dispatch = time.perf_counter()
            result = self._ops.dispatch(name, args)
            print(f"[TIMING] ops.dispatch({name}) took {time.perf_counter() - t_dispatch:.3f}s")
            self._maybe_seed_selection_for_relational_followup(network, name, result)
        else:
            result = {
                "ok": False,
                "affected_paths": [],
                "warnings": [f"Unknown tool: {name}"],
                "meta": {"tool": name},
            }

        # Special handling for search — format a friendly reply and don't
        # try to execute a scene action
        if name in ("cern.search.text", "cern.scene.search_text"):
            self._process_search_result(network, node, args, result)
            print(f"[TIMING] _process_structured_tool_call total {time.perf_counter() - t0:.3f}s")
            return

        # Special handling for spatial queries
        if name.startswith("cern.spatial."):
            self._process_spatial_result(network, node, name, args, result)
            print(f"[TIMING] _process_structured_tool_call total {time.perf_counter() - t0:.3f}s")
            return

        t_result = time.perf_counter()
        self._process_result(network, node, name, args, result)
        print(f"[TIMING] _process_result took {time.perf_counter() - t_result:.3f}s")
        print(f"[TIMING] _process_structured_tool_call total {time.perf_counter() - t0:.3f}s")

    def _process_fallback_tool_call(self, network: RunnableNetwork, node: RunnableNode, parsed: dict):
        name = parsed.get("name")
        args = parsed.get("arguments", {}) or {}

        args = self._resolve_nested_args(args, tool_name=name)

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

            if classification in ("broad_confirm", "ambiguous", "weak_match") or (requires_clarification and classification != "broad_actionable"):
                print(f"[CERNToolModifier] stopping fallback execution due to resolver classification: {classification}")
                resolver_args = dict(nested.get("call_args", {}))
                resolver_args["requested_action"] = name
                self._process_result(network, node, nested.get("function_name"), resolver_args, sub_result)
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
    
    def _store_pending_resolution(self, tool_name: str, args: dict, result: dict):
        requested_action = result.get("requested_action") or args.get("requested_action") or tool_name
        pending = PendingResolution(
            classification=result.get("classification") or "",
            query=result.get("query") or args.get("query") or args.get("source_query") or "",
            affected_paths=result.get("affected_paths") or [],
            candidate_groups=result.get("candidate_groups") or [],
            results=result.get("results") or [],
            clarification_text=result.get("clarification_text"),
            narrowing_hints=result.get("narrowing_hints") or [],
            requested_action=requested_action,
        )
        self._set_pending_resolution(pending)

        print(f"[STORE pending] owner_id={id(self._owner_node)}")
        print(f"[STORE pending] value={pending}")
        print(f"[STORE pending] node_state_after={getattr(self._owner_node, '_pending_resolution_state', None)}")


    def _clear_pending_resolution(self):
        self._set_pending_resolution(None)

    def _get_pending_resolution(self):
        return get_conversation_context().pending_resolution

    def _set_pending_resolution(self, value):
        get_conversation_context().pending_resolution = value


    def _match_pending_followup(self, user_text: str):
        text = (user_text or "").strip()
        pending = self._get_pending_resolution()

        if not pending:
            return None

        affected_paths = pending.affected_paths or []
        query = pending.query or "the previous query"
        requested_action = pending.requested_action or ""
        candidate_groups = pending.candidate_groups or []
        clarification_text = pending.clarification_text or ""
        text_lower = text.lower()

        # Deterministic follow-up handling for references like
        # "select them", "focus on them", or "show only them" after a
        # task/object resolution reply.
        if affected_paths:
            pronoun_like = any(token in text_lower for token in ("them", "those", "these", "the objects", "the object"))
            if pronoun_like:
                if any(token in text_lower for token in ("show only", "isolate", "hide everything else", "hide others", "only them")):
                    return {
                        "tool_name": "cern.scene.hide_except",
                        "tool_args": {
                            "keep_paths": affected_paths,
                            "root_path": None,
                            "source_query": query,
                        },
                        "reply_text": f"Done - I isolated the objects for '{query}'.",
                        "clear_pending": True,
                    }

                if any(token in text_lower for token in ("focus", "zoom", "frame", "center", "look at", "go to")):
                    return {
                        "tool_name": "cern.scene.focus_on",
                        "tool_args": {
                            "prim_paths": affected_paths,
                            "source_query": query,
                        },
                        "reply_text": f"Done - I focused on the objects for '{query}'.",
                        "clear_pending": True,
                    }

                if any(token in text_lower for token in ("select", "highlight", "pick", "choose", "mark")):
                    return {
                        "tool_name": "cern.scene.select",
                        "tool_args": {"prim_paths": affected_paths},
                        "reply_text": f"Done - I selected the objects for '{query}'.",
                        "clear_pending": True,
                    }

        decision = None
        if self._intent_classifier is not None:
            try:
                decision = self._intent_classifier.classify_pending_followup(
                    user_input=text,
                    requested_action=requested_action,
                    query=query,
                    clarification_text=clarification_text,
                    candidate_groups=candidate_groups,
                )
            except Exception as exc:
                print(f"[CERNToolModifier] pending follow-up LLM classification failed: {exc}")

        if decision is None:
            return None

        print(f"[CERNToolModifier] pending follow-up decision={decision}")

        if decision.action == "cancel":
            return {
                "tool_name": None,
                "tool_args": {},
                "reply_text": "Okay — I won't apply that change.",
                "clear_pending": True,
            }

        if decision.action == "confirm_all":
            if requested_action == "cern.scene.hide_except":
                return {
                    "tool_name": "cern.scene.hide_except",
                    "tool_args": {
                        "keep_paths": affected_paths,
                        "root_path": None,
                        "source_query": query,
                    },
                    "reply_text": f"Done - I isolated all matches for '{query}'.",
                    "clear_pending": True,
                }

            if requested_action == "cern.scene.ghost_except":
                return {
                    "tool_name": "cern.scene.ghost_except",
                    "tool_args": {
                        "keep_paths": affected_paths,
                        "source_query": query,
                    },
                    "reply_text": f"Done - I ghosted the context around all matches for '{query}'.",
                    "clear_pending": True,
                }

            if requested_action == "cern.scene.focus_on":
                return {
                    "tool_name": "cern.scene.focus_on",
                    "tool_args": {
                        "prim_paths": affected_paths,
                        "source_query": query,
                    },
                    "reply_text": f"Done - I focused on all matches for '{query}'.",
                    "clear_pending": True,
                }

            return {
                "tool_name": "cern.scene.select",
                "tool_args": {"prim_paths": affected_paths},
                "reply_text": f"Done - I selected all matches for '{query}'.",
                "clear_pending": True,
            }

        if decision.action == "select_group":
            selected_group = None
            for group in candidate_groups:
                label = str(group.get("label") or group.get("group_name") or "").strip()
                if label and label.lower() == decision.group_label.strip().lower():
                    selected_group = group
                    break

            if not selected_group:
                return None

            group_name = str(selected_group.get("label") or selected_group.get("group_name") or "").strip()
            group_paths = selected_group.get("top_paths") or selected_group.get("prim_paths") or []
            if not group_paths:
                return None

            if requested_action == "cern.scene.hide_except":
                return {
                    "tool_name": "cern.scene.hide_except",
                    "tool_args": {
                        "keep_paths": group_paths,
                        "root_path": None,
                        "source_query": group_name,
                    },
                    "reply_text": f"Done - I isolated {group_name}.",
                    "clear_pending": True,
                }

            if requested_action == "cern.scene.ghost_except":
                return {
                    "tool_name": "cern.scene.ghost_except",
                    "tool_args": {
                        "keep_paths": group_paths,
                        "source_query": group_name,
                    },
                    "reply_text": f"Done - I ghosted the context around {group_name}.",
                    "clear_pending": True,
                }

            if requested_action == "cern.scene.focus_on":
                return {
                    "tool_name": "cern.scene.focus_on",
                    "tool_args": {
                        "prim_paths": group_paths,
                        "source_query": group_name,
                    },
                    "reply_text": f"Done - I focused on {group_name}.",
                    "clear_pending": True,
                }

            return {
                "tool_name": "cern.scene.select",
                "tool_args": {"prim_paths": group_paths},
                "reply_text": f"Done - I selected {group_name}.",
                "clear_pending": True,
            }

        if decision.action == "narrow":
            return {
                "tool_name": None,
                "tool_args": {},
                "reply_text": (
                    f"I understood that as a narrowing instruction: '{decision.narrowing_text}'. "
                    f"Right now I don't re-run narrowing from pending state yet."
                ),
                "clear_pending": False,
            }

        return None


    def _maybe_handle_pending_followup(self, network, node) -> bool:
        pending = self._get_pending_resolution()

        if not self._ops or not pending:
            return False

        user_text = self._get_latest_user_text(network)
        followup = self._match_pending_followup(user_text)
        if not followup:
            return False

        tool_name = followup.get("tool_name")
        tool_args = followup.get("tool_args", {})
        reply_text = followup.get("reply_text", "Done.")
        clear_pending = followup.get("clear_pending", False)

        if tool_name is None:
            if clear_pending:
                self._set_pending_resolution(None)
            self._short_circuit_fired = True
            self._set_node_reply(node, reply_text, network)
            return True

        print(f"[CERNToolModifier] pending follow-up dispatch: {tool_name}({tool_args})")

        result = self._ops.dispatch(tool_name, tool_args)
        warnings = result.get("warnings") or []
        ok = result.get("ok", False)
        meta = result.get("meta") or {}

        if not ok or warnings:
            user_message = meta.get("user_message")
            if user_message:
                reply_text = user_message
            else:
                detail = "; ".join(warnings) if warnings else meta.get("error") or "unknown error"
                reply_text = f"The operation could not be completed: {detail}."
        else:
            if clear_pending:
                self._set_pending_resolution(None)

            if self._owner_node is not None:
                ctx = self._owner_node.get_conversation_context()
                ctx.last_action = tool_name

                if tool_name == "cern.scene.select":
                    ctx.last_selection_paths = tool_args.get("prim_paths", []) or []

        self._short_circuit_fired = True
        self._set_node_reply(node, reply_text, network)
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

        if classification == "broad_actionable":
            query = self._extract_query_from_args(args) or result.get("query") or "that query"
            count = result.get("match_count") or len(result.get("affected_paths") or [])
            return (
                f"Resolved query: {query}\n"
                f"Classification: broad_actionable\n"
                f"Matched objects: {count}\n"
                f"Action: applied low-risk action to all matches"
            )

        if classification == "broad_confirm":
            query = self._extract_query_from_args(args) or result.get("query") or "that query"
            count = result.get("match_count") or len(result.get("affected_paths") or [])
            return (
                f"Resolved query: {query}\n"
                f"Classification: broad_confirm\n"
                f"Matched objects: {count}\n"
                f"Action: stopped and asked whether to apply all or narrow the set"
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
    
    COUNT_PATTERNS = (
        r"\bhow many\b",
        r"\bnumber of\b",
        r"\bcount\b",
    )

    def _is_count_query(self, text: str) -> bool:
        t = (text or "").strip().lower()
        return any(re.search(p, t) for p in self.COUNT_PATTERNS)

    def _extract_count_target(self, text: str) -> str:
        t = (text or "").strip().lower()
        t = re.sub(r"[?]", "", t)

        prefixes = [
            r"^\s*how many\s+",
            r"^\s*what(?:'s| is) the number of\s+",
            r"^\s*number of\s+",
            r"^\s*count\s+",
        ]
        for p in prefixes:
            t = re.sub(p, "", t)

        t = re.sub(r"\s+(?:are there|is there|exist|exists|do we have|in the scene)\s*$", "", t)
        t = re.sub(r"^\s*(?:the|a|an)\s+", "", t)
        return t.strip()

    def _maybe_handle_count_query(self, network: RunnableNetwork, node: RunnableNode) -> bool:
        if not self._ops:
            return False

        user_text = self._get_latest_user_text(network).strip()
        if not self._is_count_query(user_text):
            return False

        query = self._extract_count_target(user_text)
        if not query:
            return False

        result = self._ops.dispatch(
            "cern.scene.search_text",
            {
                "query": query,
                "action_intent": "search",
                "emit_event": False,
            },
        )

        self._short_circuit_fired = True

        if not result.get("ok"):
            reply_text = f"I couldn't count matches for '{query}'."
        else:
            count = result.get("count", 0)
            if count == 0:
                suggestion = result.get("suggestion")
                if suggestion:
                    reply_text = f"I couldn't find any matches for '{query}'. Did you mean \"{suggestion}\"?"
                else:
                    reply_text = f"I couldn't find any matches for '{query}'."
            elif count == 1:
                reply_text = f"There is 1 match for '{query}'."
            else:
                reply_text = f"There are {count} matches for '{query}'."

        self._set_node_reply(node, reply_text, network)
        return True
