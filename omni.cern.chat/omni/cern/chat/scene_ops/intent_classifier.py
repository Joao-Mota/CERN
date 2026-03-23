"""
Semantic intent classification for CERN scene operations.

This module adds a semantic interpretation layer before deterministic tool
execution. It is intentionally conservative: when unsure, it returns UNKNOWN
and asks for clarification rather than guessing.
"""

from __future__ import annotations

from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, Field

try:
    from langchain_core.language_models import BaseLanguageModel
except Exception:  # pragma: no cover
    BaseLanguageModel = object  # type: ignore

from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import ChatPromptTemplate


class OperationType(str, Enum):
    """Supported high-level semantic operations."""

    SELECT = "select"
    HIDE_EXCEPT = "hide_except"
    GHOST_EXCEPT = "ghost_except"
    FOCUS = "focus"
    SHOW = "show"
    RESET = "reset"
    WORKSET_SAVE = "workset_save"
    WORKSET_LOAD = "workset_load"
    SEARCH = "search"
    HELP = "help"
    UNKNOWN = "unknown"


class ScopeType(str, Enum):
    """Scope / reference frame for the request."""

    ALL = "all"
    SELECTED = "selected"
    PARENT = "parent"
    REGION = "region"
    DESCENDANTS = "descendants"
    SCENE = "scene"
    OBJECT = "object"


class UserIntent(BaseModel):
    """
    Structured semantic interpretation of a user request.
    """

    operation: OperationType = Field(
        default=OperationType.UNKNOWN,
        description="Primary scene operation the user wants."
    )

    target_description: str = Field(
        default="",
        description="Natural-language description of the intended target."
    )

    scope: ScopeType = Field(
        default=ScopeType.ALL,
        description="Scope of the request."
    )

    confidence: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Confidence score between 0.0 and 1.0."
    )

    reasoning: str = Field(
        default="",
        description="Brief explanation for the classification."
    )

    alternatives: List[str] = Field(
        default_factory=list,
        description="Alternative interpretations when confidence is not high."
    )

    needs_clarification: bool = Field(
        default=False,
        description="Whether the user should be asked to clarify."
    )

    clarification_question: Optional[str] = Field(
        default=None,
        description="Question to ask when clarification is needed."
    )


class IntentClassifier:
    """
    Semantic intent classifier backed by an LLM.

    The classifier returns structured intent, not direct execution.
    """

    def __init__(self, llm: Optional[BaseLanguageModel]):
        self.llm = llm
        self.parser = JsonOutputParser(pydantic_object=UserIntent)
        self.prompt = self._build_prompt()

    def _build_prompt(self) -> ChatPromptTemplate:
        """
        Build the classification prompt.

        The prompt is conservative by design: prefer UNKNOWN over hallucinated
        certainty, and ask for clarification when the request is underspecified.
        """
        return ChatPromptTemplate.from_template(
            """
You are a semantic intent classifier for a 3D scene interaction system used on dense CERN-style industrial models.

The user may refer to:
- magnets, dipoles, quadrupoles, RF cavities
- vacuum vessels, pipes, chambers, supports
- cryogenic systems, TBW/TBV, exchangers
- detector subsystems, cables, sensors, structures
- identifiers such as document numbers or engineering references

Available operations:
- select: identify / highlight / pick objects
- hide_except: isolate by hiding everything else
- ghost_except: preserve context by ghosting everything else
- focus: frame / zoom / center on target
- show: reveal hidden content
- reset: restore normal scene/view state
- workset_save: save current state / selection / view
- workset_load: restore a saved state / selection / view
- search: locate or find components by description / identifier
- help: user asks what the system can do
- unknown: request is unclear or does not map reliably

Interpret the user request and output JSON with:
1. operation
2. target_description
3. scope
4. confidence
5. reasoning
6. alternatives
7. needs_clarification
8. clarification_question

Rules:
- Be conservative. Prefer "unknown" over a wrong guess.
- If the request is vague, set needs_clarification=true.
- If confidence is below 0.8, include alternatives when useful.
- Recognize indirect references like "these", "those", "selected objects", "their parent assembly".
- If the user mentions an identifier/reference, preserve it exactly in target_description.
- If the user clearly asks for guidance, classify as help.
- Respond ONLY with valid JSON.

User input:
{user_input}

Scene context:
{scene_context}

Previous context:
{previous_context}
"""
        )

    def classify(
        self,
        user_input: str,
        scene_context: Optional[str] = None,
        previous_context: Optional[str] = None,
    ) -> UserIntent:
        """
        Classify user input into a structured intent.

        If no LLM is available or classification fails, return a conservative
        UNKNOWN result with clarification.
        """
        cleaned_input = (user_input or "").strip()

        if not cleaned_input:
            return UserIntent(
                operation=OperationType.UNKNOWN,
                target_description="",
                confidence=0.0,
                reasoning="Empty user input.",
                needs_clarification=True,
                clarification_question="What would you like me to do in the scene?"
            )

        if self.llm is None:
            return self._fallback_unknown(
                cleaned_input,
                "No LLM available for semantic classification."
            )

        try:
            raw_chain = self.prompt | self.llm
            raw_result = raw_chain.invoke(
                {
                    "user_input": cleaned_input,
                    "scene_context": scene_context or "No specific scene context available.",
                    "previous_context": previous_context or "No previous interaction.",
                }
            )

            print(f"[IntentClassifier] raw_result type={type(raw_result)}")
            print(f"[IntentClassifier] raw_result={raw_result}")

            parsed = self.parser.invoke(raw_result)
            print(f"[IntentClassifier] parsed={parsed}")

            if isinstance(parsed, dict):
                intent = UserIntent(**parsed)
            elif isinstance(parsed, UserIntent):
                intent = parsed
            else:
                intent = UserIntent.model_validate(parsed)

            if intent.target_description is None:
                intent.target_description = ""

            return intent

        except Exception as exc:
            print(f"[IntentClassifier] classification failed: {exc}")
            return self._fallback_unknown(
                cleaned_input,
                f"Classification failed: {exc}"
            )

    def is_confident(self, intent: UserIntent, threshold: float = 0.7) -> bool:
        """
        Whether the intent is confident enough for direct execution.
        """
        return intent.confidence >= threshold and intent.operation != OperationType.UNKNOWN

    def format_clarification(self, intent: UserIntent) -> str:
        """
        Produce a user-facing clarification message.
        """
        if intent.clarification_question:
            return intent.clarification_question

        if intent.alternatives:
            alts = "\n".join(f"• {alt}" for alt in intent.alternatives)
            return f"I'm not entirely sure what you mean. Did you mean one of these?\n{alts}"

        return "Could you clarify what you want to do?"

    def format_alternatives(self, intent: UserIntent) -> str:
        """
        Format alternative interpretations for medium-confidence cases.
        """
        if not intent.alternatives:
            return ""

        alternatives = "\n".join(f"• {alt}" for alt in intent.alternatives)
        return f"\nAlternative interpretations:\n{alternatives}"

    def _fallback_unknown(self, user_input: str, reason: str) -> UserIntent:
        """
        Safe fallback used when semantic classification is unavailable or fails.
        """
        return UserIntent(
            operation=OperationType.UNKNOWN,
            target_description=user_input,
            scope=ScopeType.ALL,
            confidence=0.0,
            reasoning=reason,
            alternatives=[],
            needs_clarification=True,
            clarification_question="I'm not sure what you want to do. Could you be more specific?"
        )
