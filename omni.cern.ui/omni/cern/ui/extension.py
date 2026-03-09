import omni.ext
import omni.ui as ui
import omni.kit.app
import asyncio

from omni.kit.menu.utils import MenuHelperExtensionFull
from .window import CatalogWindow


class OmniCernUiExtension(omni.ext.IExt, MenuHelperExtensionFull):
    WINDOW_NAME = "CERN Catalog UI"
    MENU_PATH = "Window/CERN" 

    def on_startup(self, ext_id):
        self._ui = None
        ui.Workspace.set_show_window_fn(self.WINDOW_NAME, self._on_show_window)
        self.menu_startup(self._create_window, self.WINDOW_NAME, self.WINDOW_NAME, self.MENU_PATH)
        asyncio.ensure_future(self._show_next_frame())

        print("[omni.cern.ui] started")

    async def _show_next_frame(self):
        await omni.kit.app.get_app().next_update_async()
        ui.Workspace.show_window(self.WINDOW_NAME, True)

    def on_shutdown(self):
        ui.Workspace.set_show_window_fn(self.WINDOW_NAME, None)

        self.menu_shutdown()

        if self._ui:
            try:
                self._ui.destroy()
            except Exception:
                pass
            self._ui = None

        print("[omni.cern.ui] shutdown")

    def _create_window(self):
        if self._ui is None:
            self._ui = CatalogWindow(title=self.WINDOW_NAME)
        return self._ui._window

    def _on_show_window(self, visible: bool):
        w = self._create_window()
        w.visible = bool(visible)
