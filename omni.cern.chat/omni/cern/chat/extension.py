from __future__ import annotations

import omni.ext
from lc_agent import get_node_factory

from .register_chat_model import register_chat_model, unregister_chat_model


class Extension(omni.ext.IExt):
    def on_startup(self, ext_id):
        print("[omni.cern.chat] startup")

        register_chat_model()

        from .scene_ops.cern_scene_ops_network_node import CERNSceneOpsNetworkNode
        from .scene_ops.cern_scene_ops_node import CERNSceneOpsNode

        factory = get_node_factory()

        factory.register(CERNSceneOpsNode, hidden=True)
        factory.register(CERNSceneOpsNetworkNode, name="CERN Chat", multishot=False)

        try:
            from omni.ai.langchain.widget.core import ChatView
            from .chat.cern_chat_network_node_delegate import CERNChatNetworkNodeDelegate

            ChatView.add_delegate("CERNSceneOpsNetworkNode", CERNChatNetworkNodeDelegate())
        except Exception as e:
            print(f"[omni.cern.chat] ChatView delegates not registered: {e}")

    def on_shutdown(self):
        print("[omni.cern.chat] shutdown")

        try:
            unregister_chat_model()
        except Exception as e:
            print(f"[omni.cern.chat] unregister_chat_model failed: {e}")

        from .scene_ops.cern_scene_ops_network_node import CERNSceneOpsNetworkNode
        from .scene_ops.cern_scene_ops_node import CERNSceneOpsNode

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
        except Exception:
            pass
