from __future__ import annotations

from omni.ai.langchain.widget.core.agent_delegate import DefaultDelegate


class CERNRequestDelegate(DefaultDelegate):
    """
    Keep the stock ChatUSD request bar layout and styling,
    but remove the buttons we do not want.

    Important:
    - We do NOT override build_request_widget().
    - That means the stock LayoutDelegate.build_request_widget() is reused,
      so the footer keeps the same ChatUSD look.
    - We only override build_request_buttons().
    """

    def build_request_buttons(self, network, input_model):
        """
        Same hook used by the stock delegate, but with fewer buttons.
        This keeps the original ChatUSD input bar layout while removing
        upload/voice and keeping only send/stop.
        """

        def send_clicked_fn(network, model):
            prompt = self._process_prompt_for_send(model)
            if prompt:
                self._submit_prompt(network, prompt)
            model.as_string = ""

        import omni.ui as ui

        with ui.HStack():
            ui.Spacer(width=10)

            with ui.ZStack():
                self._stop_stack = ui.VStack(width=40, content_clipping=True, visible=False)
                with self._stop_stack:
                    ui.Spacer()
                    ui.Button(name="stop", height=32, width=32, clicked_fn=self.stop_astream)
                    ui.Spacer()

                self._send_stack = ui.VStack(width=40, content_clipping=True, visible=True)
                with self._send_stack:
                    ui.Spacer()
                    ui.Button(
                        name="send",
                        height=32,
                        width=32,
                        clicked_fn=lambda n=network, m=input_model: send_clicked_fn(n, m),
                    )
                    ui.Spacer()

        self.on_core_changed(network.chat_model_name, network)

    def _process_prompt_for_send(self, model):
        prompt = model.as_string
        image_path = getattr(self._field_state, "_image_path", None)
        if image_path:
            prompt = f"{prompt} @image({image_path})"
        return prompt