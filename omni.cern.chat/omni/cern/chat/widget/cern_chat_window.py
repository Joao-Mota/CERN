from __future__ import annotations

import carb.settings
import omni.ui as ui

from omni.ai.langchain.widget.core.style import chat_window_style

from .cern_chat_widget import CERNChatWidget


class CERNChatWindow(ui.Window):
    def __init__(self, window_name="CERN Chat", width=1200, height=800):
        super().__init__(window_name, width=width, height=height)

        self._network_list = None
        self._chat_widget = None

        # This is the important part: apply the same base style dict
        # used by the stock widget system.
        self.frame.style = chat_window_style

        self.frame.set_build_fn(self.build_ui)

    def build_ui(self):
        if self._network_list is None:
            use_redis = carb.settings.get_settings().get("/exts/omni.ai.langchain.widget.core/redis")
            if use_redis:
                from lc_agent.network_lists.redis_network_list import RedisNetworkList

                redis_name = carb.settings.get_settings().get("/exts/omni.ai.langchain.widget.core/redis_name")
                self._network_list = RedisNetworkList(redis_name)
            else:
                from lc_agent import JsonNetworkList

                self._network_list = JsonNetworkList()

            self._network_list.load()

        if self._chat_widget is None:
            self._chat_widget = CERNChatWidget(self._network_list)

    def destroy(self):
        if self._chat_widget:
            self._chat_widget.destroy()
            self._chat_widget = None

        if self._network_list is not None:
            self._network_list.save()
            self._network_list = None

        super().destroy()

    def __del__(self):
        print("CERNChatWindow is deleted")