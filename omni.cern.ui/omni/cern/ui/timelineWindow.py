import omni.ui as ui
import omni.timeline
from datetime import date, timedelta
from .timeline.views import TimelineView

WINDOW_NAME = "CERN Timeline"

class TimelineWindow:
    def __init__(self, title=WINDOW_NAME, width=1200, height=380, visible=False):
        self._window = ui.Window(title, width=width, height=height, visible=visible)
        self._timeline_view = None
        self._header_frame = None
        self._timeline = omni.timeline.get_timeline_interface()
        self._origin_date = date(2022, 11, 14)
        self._build_ui()
        self._configure_timeline_range()

    def _build_ui(self):
        with self._window.frame:
            with ui.VStack(spacing=2):
                self._header_frame = ui.Frame(height=56)
                self._rebuild_header()
                self._timeline_view = TimelineView(
                    build_scrubber=True,
                    build_range=True,
                    build_content=False,
                )

    def _rebuild_header(self):
        if not self._header_frame:
            return

        start_day = int(round(self._timeline.get_start_time()))
        end_day = int(round(self._timeline.get_end_time()))

        if end_day <= start_day:
            end_day = start_day + 1

        total_days = end_day - start_day + 1

        with self._header_frame:
            with ui.VStack(spacing=0):
                self._build_month_row(start_day, end_day, total_days)
                self._build_day_row(start_day, end_day, total_days)

    def _build_month_row(self, start_day, end_day, total_days):
        with ui.HStack(height=28, spacing=0):
            cursor = start_day

            while cursor <= end_day:
                current_date = self._day_to_date(cursor)
                month_start = date(current_date.year, current_date.month, 1)

                if current_date.month == 12:
                    next_month_start = date(current_date.year + 1, 1, 1)
                else:
                    next_month_start = date(current_date.year, current_date.month + 1, 1)

                month_start_day = max(start_day, self._date_to_day(month_start))
                month_end_day = min(end_day, self._date_to_day(next_month_start) - 1)

                span_days = month_end_day - month_start_day + 1
                width_pct = 100.0 * span_days / total_days

                with ui.ZStack(
                    width=ui.Percent(width_pct),
                    height=28,
                ):
                    ui.Rectangle(
                        style={
                            "background_color": 0xFF2A2A2A,
                            "border_color": 0xFF555555,
                            "border_width": 1,
                        }
                    )
                    ui.Label(
                        current_date.strftime("%B, %Y"),
                        alignment=ui.Alignment.CENTER,
                        style={"font_size": 13, "color": 0xFFD0D0D0},
                    )

                cursor = month_end_day + 1

    def _build_day_row(self, start_day, end_day, total_days):
        with ui.HStack(height=28, spacing=0):
            for day_idx in range(start_day, end_day + 1):
                d = self._day_to_date(day_idx)
                width_pct = 100.0 / total_days

                with ui.ZStack(
                    width=ui.Percent(width_pct),
                    height=28,
                ):
                    ui.Rectangle(
                        style={
                            "background_color": 0xFF1F1F1F,
                            "border_color": 0xFF4A4A4A,
                            "border_width": 1,
                        }
                    )
                    ui.Label(
                        d.strftime("%d"),
                        alignment=ui.Alignment.CENTER,
                        style={"font_size": 12, "color": 0xFFB8C7D9},
                    )

    def _day_to_date(self, day_index: int) -> date:
        return self._origin_date + timedelta(days=day_index)

    def _date_to_day(self, d: date) -> int:
        return (d - self._origin_date).days

    def _configure_timeline_range(self):
        timeline = omni.timeline.get_timeline_interface()
        timeline.set_start_time(0.0)
        timeline.set_end_time(180.0)
        timeline.set_current_time(0.0)
        timeline.set_time_codes_per_second(1.0)

    def show(self):
        if self._window:
            self._window.visible = True

    def hide(self):
        if self._window:
            self._window.visible = False

    def destroy(self):
        if self._timeline_view:
            self._timeline_view.destroy()
            self._timeline_view = None
        self._window = None
