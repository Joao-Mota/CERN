from langchain_core.messages import AIMessage
from lc_agent import NetworkModifier, NetworkNode, RunnableNetwork


class CERNSceneOpsPromoteLastNodeModifier(NetworkModifier):
    """
    Promote the single leaf node's final output to the visible wrapper network,
    and keep a lighter process summary in the leaf for Expand.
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

        final_content = content

        process_summary = None
        try:
            process_summary = node.metadata.get("process_summary")
        except Exception:
            process_summary = None

        if isinstance(network, NetworkNode):
            network.outputs = AIMessage(content=final_content)
            network._event_callback(
                RunnableNetwork.Event.NODE_INVOKED,
                {"node": network, "network": network},
            )

        # Replace leaf content so Expand shows process details instead of duplicating final reply
        if process_summary and hasattr(outputs, "content"):
            outputs.content = process_summary
