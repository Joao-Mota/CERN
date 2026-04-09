from __future__ import annotations

import omni.ui as ui
from omni.ai.langchain.widget.core.agent_delegate import DefaultDelegate
from omni.ai.langchain.widget.core.utils.formated_text import FormatedText


class CERNAgentDelegate(DefaultDelegate):
    """
    Same general behavior as the stock delegate, but with Copy-text removed
    from both:
    - the hover actions on user messages
    - the footer actions on assistant messages
    """

    def build_agent_widget(self, network, agent):
        def _collapse(expand_body_frame, collapsed_body_frame, collapse_btn):
            if collapse_btn.checked:
                collapsed_body_frame.rebuild()
                expand_body_frame.visible = False
                collapsed_body_frame.visible = True
            else:
                expand_body_frame.visible = True
                collapsed_body_frame.visible = False

        def _body_content():
            style_name = "Label.User" if agent.name == "UserAgent" else "Label.Agent"
            with ui.VStack(height=0):
                FormatedText(self._get_agent_output(agent), style_name=style_name, scroll_to_bottom=False)

        def _build_collapse_button():
            with ui.HStack(width=0):
                ui.Spacer(width=10)
                with ui.ZStack(width=28):
                    btn = ui.ToolButton(name="collapse", width=28, height=28, visible=False)
                    ui.Spacer()
                ui.Spacer(width=10)
            return btn

        def _build_delete_button_only():
            btn_stack = ui.VStack(width=0, height=30, visible=False)
            with btn_stack:
                ui.Spacer(height=4)
                with ui.ZStack():
                    ui.Rectangle(style_type_name_override="Rectangle.User.Buttons")
                    with ui.HStack():
                        with ui.VStack():
                            ui.Spacer()
                            ui.Button(
                                name="delete",
                                image_width=20,
                                image_height=20,
                                height=0,
                                clicked_fn=lambda n=network, a=agent: self.delete_agent(n, a),
                            )
                            ui.Spacer()
            return btn_stack

        with ui.VStack():
            with ui.HStack():
                if agent.name == "UserAgent":
                    ui.Spacer(width=ui.Fraction(2))
                    stack = ui.ZStack(width=ui.Fraction(8))
                    with stack:
                        ui.Rectangle(style_type_name_override="Rectangle.User")
                        ui.Spacer(height=45)
                        with ui.VStack():
                            ui.Spacer(height=10)
                            with ui.HStack(height=0):
                                ui.Spacer(width=15)
                                data = self._build_agent_body(network, agent)
                                ui.Spacer(width=2)
                            ui.Spacer(height=10)

                        # Hover actions: delete only, no Copy-text
                        with ui.HStack():
                            ui.Spacer()
                            btn_stack = _build_delete_button_only()
                            ui.Spacer(width=4)

                    ui.Spacer(width=2)

                    def on_hovered(hovered):
                        btn_stack.visible = hovered

                    stack.set_mouse_hovered_fn(lambda hovered: on_hovered(hovered))
                else:
                    collapse_height = 100

                    btn = _build_collapse_button()
                    self._build_agent_icon(network, agent)
                    ui.Spacer(width=20)

                    expand_body_frame = ui.Frame()
                    with expand_body_frame:
                        with ui.VStack(height=0):
                            data = self._build_agent_body(network, agent)

                    collapsed_body_frame = ui.ScrollingFrame(
                        height=collapse_height,
                        visible=False,
                        horizontal_scrollbar_policy=ui.ScrollBarPolicy.SCROLLBAR_ALWAYS_OFF,
                        vertical_scrollbar_policy=ui.ScrollBarPolicy.SCROLLBAR_ALWAYS_OFF,
                    )
                    collapsed_body_frame.set_build_fn(_body_content)

                    def frame_size_changed():
                        if expand_body_frame.computed_height > collapse_height:
                            btn.visible = True

                    expand_body_frame.set_computed_content_size_changed_fn(frame_size_changed)
                    btn.set_clicked_fn(lambda b=btn: _collapse(expand_body_frame, collapsed_body_frame, btn))

            self._build_agent_footer(network, agent)

        return data

    def _build_agent_footer(self, network, agent):
        def refresh_agent(network, node):
            children = network.get_all_children(node)
            for child in children:
                network.remove_node(child)

            parents = network.get_parents(node)
            if parents:
                parent = parents[0]
                parent.invoked = False
            network.remove_node(node)
            self._process_network(network)

        with ui.VStack():
            ui.Spacer(height=10)
            if agent.name != "UserAgent":
                with ui.HStack(height=40):
                    ui.Spacer(width=95)
                    ui.Label(agent.name or type(agent).__name__, name="bot_name", width=0)
                    ui.Spacer(width=20)
                    ui.Button(name="Thumb-up", width=30, enabled=0)
                    ui.Button(name="Thumb-down", width=30, enabled=0)

                    # Copy-text intentionally removed here

                    ui.Spacer()
                    ui.Button(name="delete", width=30, clicked_fn=lambda n=network, a=agent: self.delete_agent(n, a))
                    ui.Button(
                        name="refresh",
                        width=30,
                        clicked_fn=lambda n=network, a=agent: refresh_agent(n, a),
                        visible=network.name == "Main",
                    )
                ui.Spacer(height=10)

                agent_error = agent.metadata.get("error", None)
                if agent_error:

                    def split_string(string, limit):
                        words = string.split()
                        lines = []
                        temp_line = ""

                        for word in words:
                            if len(temp_line) + len(word) + 1 > limit:
                                lines.append(temp_line.strip())
                                temp_line = ""
                            temp_line += word + " "
                        lines.append(temp_line.strip())

                        return "\n".join(lines)

                    ui.Spacer(width=15)
                    if agent_error.startswith("Network length"):
                        error_text = "Network length"
                    elif "unauthorized" in agent_error.lower():
                        error_text = "API Key Unauthorized. Please check your API Key and restart Kit."
                    else:
                        error_text = "Error"

                    with ui.HStack(height=40):
                        ui.Spacer(width=95)
                        ui.Label(error_text, name="error", width=0, tooltip=split_string(str(agent_error), 100))

                num_tokens = agent.metadata.get("num_tokens", 0)
                num_input_tokens = agent.metadata.get("num_input_tokens", 0)

                num_tokens_text = ""
                if num_input_tokens:
                    num_tokens_text = f"{num_input_tokens} / {num_tokens or 0}"
                elif num_tokens:
                    num_tokens_text = f"{num_tokens}"

                tokens_label = ui.Label(num_tokens_text, width=0)

                if self._data:
                    self._data.tokens = tokens_label
                    tooltip = self._get_tokens_tooltip(agent)
                    if tooltip:
                        self._data.tokens.tooltip = tooltip
                    self._data = None