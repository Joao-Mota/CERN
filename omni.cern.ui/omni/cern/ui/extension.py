import omni.ext
import omni.ui as ui
import omni.kit.app
import asyncio

from omni.kit.menu.utils import add_menu_items, remove_menu_items, MenuItemDescription
from .controlsWindow import ControlsWindow
from .infoWindow import InfoWindow
from .minimapWindow import MinimapWindow
from .hierarchyWindow import HierarchyWindow 


class OmniCernUiExtension(omni.ext.IExt):
    CONTROLS_WINDOW_NAME = "CERN Controls"
    INFO_WINDOW_NAME = "CERN Info"
    MINIMAP_WINDOW_NAME = "CERN Minimap"
    HIERARCHY_WINDOW_NAME = "CERN Hierarchy" 

    def on_startup(self, ext_id):
        self._controls_ui = None
        self._info_ui = None
        self._minimap_ui = None
        self._hierarchy_ui = None  
        self._menu_items = None
        self._show_task = None

        ui.Workspace.set_show_window_fn(self.CONTROLS_WINDOW_NAME, self.on_show_controls_window)
        ui.Workspace.set_show_window_fn(self.INFO_WINDOW_NAME, self.on_show_info_window)
        ui.Workspace.set_show_window_fn(self.MINIMAP_WINDOW_NAME, self.on_show_minimap_window)
        ui.Workspace.set_show_window_fn(self.HIERARCHY_WINDOW_NAME, self.on_show_hierarchy_window)  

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
            MenuItemDescription(  
                name=self.HIERARCHY_WINDOW_NAME,
                onclick_fn=self.toggle_hierarchy_window,
            ),
        ]
        add_menu_items(self._menu_items, "Window")

        self._show_task = asyncio.ensure_future(self.show_next_frame())

    async def show_next_frame(self):
        await omni.kit.app.get_app().next_update_async()
        ui.Workspace.show_window(self.CONTROLS_WINDOW_NAME, True)
        ui.Workspace.show_window(self.INFO_WINDOW_NAME, True)
        ui.Workspace.show_window(self.MINIMAP_WINDOW_NAME, True)
        ui.Workspace.show_window(self.HIERARCHY_WINDOW_NAME, True)  

    def on_shutdown(self):
        # Set show_window_fn to None to hide all windows properly
        ui.Workspace.set_show_window_fn(self.CONTROLS_WINDOW_NAME, None)
        ui.Workspace.set_show_window_fn(self.INFO_WINDOW_NAME, None)
        ui.Workspace.set_show_window_fn(self.MINIMAP_WINDOW_NAME, None)
        ui.Workspace.set_show_window_fn(self.HIERARCHY_WINDOW_NAME, None)

        # Remove menu items
        if self._menu_items:
            remove_menu_items(self._menu_items, "Window")
            self._menu_items = None

        if self._show_task and not self._show_task.done():
            self._show_task.cancel()
        self._show_task = None

        # Clean up UI windows properly
        self._destroy_window_attr("_controls_ui", "controls")
        self._destroy_window_attr("_info_ui", "info")
        self._destroy_window_attr("_minimap_ui", "minimap")
        self._destroy_window_attr("_hierarchy_ui", "hierarchy")

    def _destroy_window_attr(self, attr_name, window_name):
        window_obj = getattr(self, attr_name, None)
        if window_obj:
            try:
                window_obj.destroy()
                print(f"{window_name} window destroyed successfully.")
            except Exception as e:
                print(f"Failed to destroy {window_name} window: {e}")
            finally:
                setattr(self, attr_name, None)
                print(f"{window_name} window reference cleared.")
        else:
            print(f"{window_name} window already destroyed or not initialized.")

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

    def create_hierarchy_window(self): 
        if self._hierarchy_ui is None:
            self._hierarchy_ui = HierarchyWindow(title=self.HIERARCHY_WINDOW_NAME)
        return self._hierarchy_ui._window

    def toggle_controls_window(self):
        w = self.create_controls_window()
        w.visible = not w.visible

    def toggle_info_window(self):
        w = self.create_info_window()
        w.visible = not w.visible

    def toggle_minimap_window(self):
        w = self.create_minimap_window()
        w.visible = not w.visible

    def toggle_hierarchy_window(self): 
        w = self.create_hierarchy_window()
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

    def on_show_hierarchy_window(self, visible: bool): 
        w = self.create_hierarchy_window()
        w.visible = bool(visible)
