from lc_agent import NetworkNode
from ..widget.network_node_delegate import NetworkNodeDelegate
import omni.ui as ui


class CERNChatNetworkNodeDelegate(NetworkNodeDelegate):
    """
    Render the visible wrapper node using the most useful child output when available,
    but use the local widget delegate path instead of the stock Omni one.
    """

    def __init__(self):
        super().__init__()
        raise RuntimeError("USING MY CERNChatNetworkNodeDelegate")

    def _get_display_node(self, network, node):
        try:
            children = network.get_children(node) or []
        except Exception:
            children = []

        for child in reversed(children):
            outputs = getattr(child, "outputs", None)
            if outputs is None:
                continue

            content = getattr(outputs, "content", None)
            if isinstance(content, str) and content.strip():
                return child

        return node

    def need_rebuild_agent_widget(self, network, node: NetworkNode, data) -> bool:
        display_node = self._get_display_node(network, node)
        return NetworkNodeDelegate.need_rebuild_agent_widget(self, network, display_node, data)

    def _build_agent_body(self, network, node: NetworkNode):
        display_node = self._get_display_node(network, node)
        return NetworkNodeDelegate._build_agent_body(self, network, display_node)