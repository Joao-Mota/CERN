from __future__ import annotations

import carb.settings
import omni.ui as ui

from omni.ai.langchain.widget.core.chat_view import ChatView, CHAT_MODEL_SETTING

from .cern_request_delegate import CERNRequestDelegate


class CERNChatView(ChatView):
    FIXED_NODE_NAME = "CERNSceneOpsNetworkNode"

    def __init__(self, network=None, **kwargs):
        super().__init__(network=network, **kwargs)
        self.delegate = CERNRequestDelegate()

    def build_startup(self):
        """
        Single-agent startup screen for the CERN chat.
        We do not expose the generic node list from the base ChatUSD UI.
        """
        if not self._network:
            return

        self._network.default_node = self.FIXED_NODE_NAME

        from lc_agent import get_chat_model_registry

        agent_cores = get_chat_model_registry().get_registered_names()
        default_chat_model_name = carb.settings.get_settings().get(CHAT_MODEL_SETTING)
        default_chat_model_index = next((i for i, x in enumerate(agent_cores) if x == default_chat_model_name), 0)

        def core_changed(chat_model_name, network):
            network.chat_model_name = chat_model_name
            for delegate_name in self._registered_delegates:
                for delegate in self._registered_delegates[delegate_name]:
                    delegate.on_core_changed(chat_model_name, network)
            carb.settings.get_settings().set(CHAT_MODEL_SETTING, chat_model_name)

        def build_examples(examples):
            if not examples:
                return

            with ui.VStack():
                ui.Spacer(height=30)
                ui.Label("Examples", height=0, name="new_conversation")
                ui.Spacer(height=30)

                for example in examples:
                    with ui.HStack(height=46):
                        ui.Spacer()
                        ui.Button(
                            example,
                            height=40,
                            width=0,
                            name="example_conversation",
                            clicked_fn=lambda example=example: self._example_conversation_clicked(example),
                        )
                        ui.Spacer()
                    ui.Spacer(height=10)

        dummy = None
        description = ""
        examples = []
        try:
            from lc_agent import get_node_factory
            dummy = get_node_factory().create_node(self.FIXED_NODE_NAME)
            description = dummy.metadata.get("description", "")
            examples = dummy.metadata.get("examples", [])
        except Exception:
            description = "CERN scene operations agent."

        with ui.VStack():
            ui.Spacer(height=50)
            ui.Label("NEW CHAT", height=0, name="new_conversation")
            ui.Spacer(height=32)

            if description:
                ui.Label(description, name="agent_desp", word_wrap=True, alignment=ui.Alignment.CENTER)
                ui.Spacer(height=28)

            with ui.HStack():
                ui.Spacer()
                with ui.HStack(width=350):
                    ui.Label("Chat Model:", width=100, name="model_name")
                    combo_box_items = agent_cores or ["No Chat Model Loaded"]
                    enabled = bool(agent_cores)
                    with ui.ZStack():
                        model_cores = ui.ComboBox(
                            default_chat_model_index,
                            *combo_box_items,
                            name="model-combo",
                            enabled=enabled,
                        ).model
                        with ui.VStack():
                            ui.Spacer(height=3)
                            with ui.HStack():
                                ui.Spacer()
                                with ui.ZStack(width=20, height=20):
                                    ui.Rectangle()
                                    ui.Image(name="combo_button")
                            ui.Spacer(height=3)
                ui.Spacer()

            ui.Spacer(height=30)
            build_examples(examples)

        self._agent_selection_changed_fn = lambda *_: None

        if agent_cores:
            core_changed(agent_cores[default_chat_model_index], self._network)