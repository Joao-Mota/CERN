from lc_agent import NetworkNode
from omni.ai.langchain.widget.core.network_node_delegate import NetworkNodeDelegate


class CERNChatNetworkNodeDelegate(NetworkNodeDelegate):
    """
    Render the visible wrapper node using the most useful child output when available.

    This fixes the case where:
    - the worker child finishes,
    - the final reply exists in the expanded tree,
    - but the wrapper row keeps spinning.
    """

    def __init__(self):
        super().__init__()

    def _get_display_node(self, network, node):
        try:
            children = network.get_children(node) or []
        except Exception:
            children = []

        # Prefer the last child that already has visible text content.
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

        # If the child has the final content, render that instead of the wrapper row.
        return NetworkNodeDelegate._build_agent_body(self, network, display_node)
