from __future__ import annotations

import omni.ext
from lc_agent import get_node_factory

from .register_chat_model import register_chat_model, unregister_chat_model


class Extension(omni.ext.IExt):
    def on_startup(self, ext_id):
        print("[omni.cern.chat] startup")

        self._chat_window = None

        register_chat_model()

        from .scene_ops.scene_ops_network_node import CERNSceneOpsNetworkNode
        from .scene_ops.scene_ops_node import CERNSceneOpsNode

        factory = get_node_factory()

        factory.register(CERNSceneOpsNode, hidden=True)
        factory.register(CERNSceneOpsNetworkNode, name="CERN Chat", multishot=False)

        try:
            from omni.ai.langchain.widget.core import ChatView
            from .chat.cern_chat_network_node_delegate import CERNChatNetworkNodeDelegate
            from .widget.cern_agent_delegate import CERNAgentDelegate

            # Custom node rendering for your CERN scene-ops node
            ChatView.add_delegate("CERNSceneOpsNetworkNode", CERNChatNetworkNodeDelegate())

            # Override default message rendering for normal chat messages
            # so buttons like Copy-text can be removed.
            ChatView.add_delegate("Assistant", CERNAgentDelegate())
            ChatView.add_delegate("UserAgent", CERNAgentDelegate())
        except Exception as e:
            print(f"[omni.cern.chat] ChatView delegates not registered: {e}")

        try:
            from .widget.cern_chat_window import CERNChatWindow

            self._chat_window = CERNChatWindow()
            self._chat_window.visible = True
            print("[omni.cern.chat] CERNChatWindow created")
        except Exception as e:
            import traceback
            traceback.print_exc()
            print(f"[omni.cern.chat] CERNChatWindow failed to open: {e}")

    def on_shutdown(self):
        print("[omni.cern.chat] shutdown")

        try:
            if self._chat_window is not None:
                self._chat_window.destroy()
                self._chat_window = None
        except Exception as e:
            print(f"[omni.cern.chat] chat window destroy failed: {e}")

        try:
            unregister_chat_model()
        except Exception as e:
            print(f"[omni.cern.chat] unregister_chat_model failed: {e}")

        from .scene_ops.scene_ops_network_node import CERNSceneOpsNetworkNode
        from .scene_ops.scene_ops_node import CERNSceneOpsNode

        factory = get_node_factory()

        for cls in (
            CERNSceneOpsNetworkNode,
            CERNSceneOpsNode,
        ):
            try:
                factory.unregister(cls)
            except Exception:
                pass

        try:
            from omni.ai.langchain.widget.core import ChatView

            ChatView.remove_delegate("CERNSceneOpsNetworkNode")
            ChatView.remove_delegate("Assistant")
            ChatView.remove_delegate("UserAgent")
        except Exception:
            pass