from __future__ import annotations

import omni.ui as ui
from lc_agent import RunnableNetwork
from omni.ai.langchain.widget.core.chat_widget import ChatWidget, _SaveNetworkModifier

from .cern_chat_view import CERNChatView


class CERNChatWidget(ChatWidget):
    def build_body(self):
        with ui.VStack():
            with ui.ZStack(height=32):
                with ui.HStack():
                    header_background = ui.Rectangle(width=260, name="history")
                    ui.Rectangle(name="header_view_background")

                with ui.HStack():
                    list_view_toggle = ui.ToolButton(width=32, name="list_view_toggle")
                    header_spacer = ui.Spacer(width=260 - 64)
                    ui.Button(width=32, name="new_chat", clicked_fn=self.new)
                    ui.Spacer()

            with ui.HStack():
                self._chat_history_frame = ui.Frame(width=0)
                with self._chat_history_frame:
                    self._chat_history_widget = self.build_history()

                with ui.Frame():
                    self._chat_view = self.build_view()

        def toggle_history():
            header_background.visible = not header_background.visible
            header_spacer.visible = not header_spacer.visible
            self._chat_history_frame.visible = not self._chat_history_frame.visible

        list_view_toggle.set_clicked_fn(toggle_history)

    def build_view(self):
        return CERNChatView()

    def new(self, **kwargs):
        kwargs["name"] = kwargs.get("name", "Main")
        network = super().new(**kwargs)
        network.default_node = CERNChatView.FIXED_NODE_NAME
        return network

    def _set_network(self, network: RunnableNetwork):
        old_network = self._chat_view.network
        if old_network:
            old_modifier_id = old_network.get_modifier_id(_SaveNetworkModifier)
            if old_modifier_id is not None:
                old_network.remove_modifier(old_modifier_id)

        self._chat_view.network = network

        # No agent_combo here on purpose.

        if network.get_modifier_id(_SaveNetworkModifier) is None and self._network_list:
            network.add_modifier(_SaveNetworkModifier(self._network_list))