import omni.ui as ui
from omni.ai.langchain.widget.core.agent_delegate import DefaultDelegate
from omni.ui import color as cl

STYLE = {
    "Label.Tool": {
        "color": cl.input_border_color,
        "font_size": 14,
        "margin": 5,
    }
}


class SupervisorNodeDelegate(DefaultDelegate):
    """
    Hide raw supervisor routing text from the main visible chat flow.
    """

    def build_agent_widget(self, network, node):
        text = ""
        outputs = getattr(node, "outputs", None)
        if outputs is not None and hasattr(outputs, "content"):
            text = str(getattr(outputs, "content", "") or "").strip()

        tool_calls = []
        if outputs is not None and hasattr(outputs, "tool_calls"):
            tool_calls = getattr(outputs, "tool_calls", None) or []

        route_hint = text.startswith("CERN_") or text.startswith("FINAL ")

        with ui.ZStack(style=STYLE):
            ui.Rectangle(style_type_name_override="Rectangle.Bot.ChatGPT")

            with ui.HStack():
                ui.Spacer(width=75)

                if route_hint:
                    ui.Label("Planning the scene operation...", style_type_name_override="Label.Tool")
                elif tool_calls:
                    tool_names = []
                    for tool_call in tool_calls:
                        if isinstance(tool_call, dict):
                            tool_names.append(tool_call.get("name", "tool"))
                        else:
                            tool_names.append("tool")
                    label = "Tool: " + ", ".join(tool_names) if tool_names else "Choosing a Tool..."
                    ui.Label(label, style_type_name_override="Label.Tool")
                else:
                    ui.Label("Planning...", style_type_name_override="Label.Tool")


class ToolNodeDelegate(DefaultDelegate):
    def build_agent_widget(self, network, node):
        ui.Line(height=2, tooltip="Tool Invoked")
