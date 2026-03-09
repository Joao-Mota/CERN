import omni.ext
from lc_agent import get_node_factory
from .nodes.network_node import CERNNetworkNode

class Extension(omni.ext.IExt):
    def on_startup(self, ext_id):

        get_node_factory().register(
            CERNNetworkNode,
            name="CERN Agent",
            enable_code_interpreter=False,
            hidden=False,
        )

        print("[omni.cern.chatusdmodel] on_startup")

    def on_shutdown(self):
        try:
            get_node_factory().unregister(CERNNetworkNode)
        except Exception:
            pass
