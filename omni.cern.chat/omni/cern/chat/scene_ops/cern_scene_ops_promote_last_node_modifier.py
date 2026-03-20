from langchain_core.messages import AIMessage
from lc_agent import NetworkModifier, NetworkNode, RunnableNetwork


class CERNSceneOpsPromoteLastNodeModifier(NetworkModifier):
    """
    Promote the single leaf node's final output to the visible wrapper network.

    This is what makes the main chat row show the final reply instead of keeping
    the worker reply only under Expand.
    """

    async def on_end_invoke_async(self, network: "CERNSceneOpsNetworkNode"):
        try:
            leafs = network.get_leaf_nodes()
        except Exception:
            return

        if len(leafs) != 1:
            return

        node = leafs[0]
        outputs = getattr(node, "outputs", None)
        if outputs is None:
            return

        content = getattr(outputs, "content", None)
        if not isinstance(content, str) or not content.strip():
            return

        if isinstance(network, NetworkNode):
            network.outputs = AIMessage(content=content)
            network._event_callback(
                RunnableNetwork.Event.NODE_INVOKED,
                {"node": network, "network": network},
            )
