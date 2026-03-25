import omni.ext
import omni.ui as ui
import omni.kit.app
import asyncio

from omni.kit.menu.utils import add_menu_items, remove_menu_items, MenuItemDescription
from .controlsWindow import ControlsWindow
from .infoWindow import InfoWindow
from .minimapWindow import MinimapWindow


class OmniCernUiExtension(omni.ext.IExt):
    CONTROLS_WINDOW_NAME = "CERN Controls"
    INFO_WINDOW_NAME = "CERN Info"
    MINIMAP_WINDOW_NAME = "CERN Minimap"

    def on_startup(self, ext_id):
        self._controls_ui = None
        self._info_ui = None
        self._minimap_ui = None
        self._menu_items = None

        ui.Workspace.set_show_window_fn(self.CONTROLS_WINDOW_NAME, self.on_show_controls_window)
        ui.Workspace.set_show_window_fn(self.INFO_WINDOW_NAME, self.on_show_info_window)
        ui.Workspace.set_show_window_fn(self.MINIMAP_WINDOW_NAME, self.on_show_minimap_window)

        self._menu_items = [
            MenuItemDescription(
                name=self.CONTROLS_WINDOW_NAME,
                onclick_fn=self.toggle_controls_window,
            ),
            MenuItemDescription(
                name=self.INFO_WINDOW_NAME,
                onclick_fn=self.toggle_info_window,
            ),
            MenuItemDescription(
                name=self.MINIMAP_WINDOW_NAME,
                onclick_fn=self.toggle_minimap_window,
            ),
        ]
        add_menu_items(self._menu_items, "Window")

        asyncio.ensure_future(self.show_next_frame())

    async def show_next_frame(self):
        await omni.kit.app.get_app().next_update_async()
        ui.Workspace.show_window(self.CONTROLS_WINDOW_NAME, True)
        ui.Workspace.show_window(self.INFO_WINDOW_NAME, True)
        ui.Workspace.show_window(self.MINIMAP_WINDOW_NAME, True)

    def on_shutdown(self):
        ui.Workspace.set_show_window_fn(self.CONTROLS_WINDOW_NAME, None)
        ui.Workspace.set_show_window_fn(self.INFO_WINDOW_NAME, None)
        ui.Workspace.set_show_window_fn(self.MINIMAP_WINDOW_NAME, None)

        if self._menu_items:
            remove_menu_items(self._menu_items, "Window")
            self._menu_items = None

        if self._controls_ui:
            try:
                self._controls_ui.destroy()
            except Exception:
                pass
            self._controls_ui = None

        if self._info_ui:
            try:
                self._info_ui.destroy()
            except Exception:
                pass
            self._info_ui = None

        if self._minimap_ui:
            try:
                self._minimap_ui.destroy()
            except Exception:
                pass
            self._minimap_ui = None

    def create_controls_window(self):
        if self._controls_ui is None:
            self._controls_ui = ControlsWindow(title=self.CONTROLS_WINDOW_NAME)
        return self._controls_ui._window

    def create_info_window(self):
        if self._info_ui is None:
            self._info_ui = InfoWindow(title=self.INFO_WINDOW_NAME)
        return self._info_ui._window

    def create_minimap_window(self):
        if self._minimap_ui is None:
            self._minimap_ui = MinimapWindow(title=self.MINIMAP_WINDOW_NAME)
        return self._minimap_ui._window

    def toggle_controls_window(self):
        w = self.create_controls_window()
        w.visible = not w.visible

    def toggle_info_window(self):
        w = self.create_info_window()
        w.visible = not w.visible

    def toggle_minimap_window(self):
        w = self.create_minimap_window()
        w.visible = not w.visible

    def on_show_controls_window(self, visible: bool):
        w = self.create_controls_window()
        w.visible = bool(visible)

    def on_show_info_window(self, visible: bool):
        w = self.create_info_window()
        w.visible = bool(visible)

    def on_show_minimap_window(self, visible: bool):
        w = self.create_minimap_window()
        w.visible = bool(visible)
