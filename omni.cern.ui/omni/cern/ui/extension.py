import omni.ext
import omni.ui as ui
import omni.kit.app
import asyncio

from omni.kit.menu.utils import add_menu_items, remove_menu_items, MenuItemDescription
from .window import CatalogWindow


class OmniCernUiExtension(omni.ext.IExt):
    WINDOW_NAME = "CERN UI"

    def on_startup(self, ext_id):
        self._ui = None
        self._menu_items = None

        ui.Workspace.set_show_window_fn(self.WINDOW_NAME, self.on_show_window)

        self._menu_items = [MenuItemDescription(
            name=self.WINDOW_NAME,
            onclick_fn=self.toggle_window,
        )]
        add_menu_items(self._menu_items, "Window")

        asyncio.ensure_future(self.show_next_frame())

    async def show_next_frame(self):
        await omni.kit.app.get_app().next_update_async()
        ui.Workspace.show_window(self.WINDOW_NAME, True)

    def on_shutdown(self):
        ui.Workspace.set_show_window_fn(self.WINDOW_NAME, None)

        if self._menu_items:
            remove_menu_items(self._menu_items, "Window")
            self._menu_items = None

        if self._ui:
            try:
                self._ui.destroy()
            except Exception:
                pass
            self._ui = None

    def create_window(self):
        if self._ui is None:
            self._ui = CatalogWindow(title=self.WINDOW_NAME)
        return self._ui._window

    def toggle_window(self):
        w = self.create_window()
        w.visible = not w.visible

    def on_show_window(self, visible: bool):
        w = self.create_window()
        w.visible = bool(visible)
