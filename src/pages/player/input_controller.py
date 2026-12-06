from gi.repository import Gdk, GLib, Gtk

from .bindings import MOUSE_BUTTONS, key_combo

SPACE_HOLD_MS = 500
MAX_VOLUME = 150


class ScrubPauseGuard:

    def __init__(self):
        self.pending = 0
        self.playing_on_press = False

    def begin_scrub(self, currently_paused: bool) -> bool:
        self.playing_on_press = not currently_paused
        if self.playing_on_press:
            self.pending += 1
            return True
        return False

    def end_scrub(self) -> bool:
        if self.playing_on_press:
            self.pending += 1
            self.playing_on_press = False
            return True
        return False

    def consume_if_guarded(self) -> bool:
        if self.pending > 0:
            self.pending -= 1
            return True
        return False

    def reset(self):
        self.pending = 0
        self.playing_on_press = False


class PlayerInputController:

    def __init__(self, window_handle, video_overlay, volume_menu_btn, volume_scale,
                 volume_scale_adj, progress_scale, nonrepeat_keys: set,
                 app_has_accel, has_visible_dialog, get_focus,
                 is_hovering_ui, is_paused, on_command, on_set_paused,
                 on_toggle_pause, on_toggle_mute, on_go_chapter_start,
                 on_show_ui, on_hide_ui_timeout, on_show_speed_text,
                 on_set_speed, on_get_speed, on_set_targetable):
        self.volume_scale_adj = volume_scale_adj
        self.nonrepeat_keys = nonrepeat_keys
        self.app_has_accel = app_has_accel
        self.has_visible_dialog = has_visible_dialog
        self.get_focus = get_focus
        self.is_hovering_ui = is_hovering_ui
        self.is_paused = is_paused
        self.on_command = on_command
        self.on_set_paused = on_set_paused
        self.on_toggle_pause = on_toggle_pause
        self.on_show_ui = on_show_ui
        self.on_hide_ui_timeout = on_hide_ui_timeout
        self.on_show_speed_text = on_show_speed_text
        self.on_set_speed = on_set_speed
        self.on_get_speed = on_get_speed
        self.on_set_targetable = on_set_targetable

        self.scrub_guard = ScrubPauseGuard()
        self.fine_tuning = False
        self.click_holding = False
        self.space_pressed = False
        self.space_holding = False
        self.space_source = 0
        self.normal_speed = 1.0
        self.wheel_y = 0.0
        self.pressed_keys = set()

        for number, button in MOUSE_BUTTONS.items():
            click = Gtk.GestureClick(button=number)
            click.connect("pressed", self.on_click_pressed, button)
            click.connect("released", self.on_click_released, button)
            video_overlay.add_controller(click)

        long_press = Gtk.GestureLongPress()
        long_press.connect("pressed", self.on_click_hold)
        long_press.connect("end", self.cancel_click_hold)
        long_press.connect("cancelled", self.cancel_click_hold)
        window_handle.add_controller(long_press)

        for controller in window_handle.observe_controllers():
            if isinstance(controller, Gtk.GestureClick):
                controller.set_propagation_phase(Gtk.PropagationPhase.NONE)
                controller.set_button(9)

        wheel = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        wheel.connect("scroll", self.on_video_scroll)
        video_overlay.add_controller(wheel)

        volume_wheel = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        volume_wheel.connect("scroll", self.on_volume_scroll)
        volume_scale.add_controller(volume_wheel)

        volume_middle_click = Gtk.GestureClick(button=2)
        volume_middle_click.connect("pressed", lambda *args: on_toggle_mute())
        volume_menu_btn.add_controller(volume_middle_click)

        progress_middle_click = Gtk.GestureClick(button=2)
        progress_middle_click.connect("pressed", on_go_chapter_start)
        progress_scale.add_controller(progress_middle_click)

        for controller in progress_scale.observe_controllers():
            if isinstance(controller, Gtk.GestureDrag):
                controller.connect("drag-begin", self.on_progress_pressed)
                controller.connect("drag-end", self.on_progress_released)
            if isinstance(controller, Gtk.GestureLongPress):
                controller.connect("pressed", lambda *args: setattr(self, "fine_tuning", True))
                controller.connect("end", lambda *args: setattr(self, "fine_tuning", False))

        self.keys = Gtk.EventControllerKey()
        self.keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.keys.connect("key-pressed", self.on_key_event, "keypress")
        self.keys.connect("key-released", self.on_key_event, "keyup")

    def attach_window(self, window):
        window.add_controller(self.keys)

    def detach_window(self, window):
        if window is not None and self.keys.get_widget() is window:
            window.remove_controller(self.keys)

    def on_window_inactive(self):
        self.cancel_click_hold()
        self.set_space_holding(False)

    def start_fast_playback(self):
        self.on_set_paused(False)
        self.normal_speed = self.on_get_speed()
        fast = self.normal_speed * 2
        self.on_set_speed(fast)
        self.on_show_speed_text(f"{fast:g}× ⯈⯈", "100000000")

    def stop_fast_playback(self):
        self.on_set_speed(self.normal_speed)
        self.on_show_speed_text(f"{self.normal_speed:g}×")

    def on_key_event(self, controller, keyval, keycode, state, kind):
        if self.has_visible_dialog():
            return Gdk.EVENT_PROPAGATE
        focus = self.get_focus()
        if isinstance(focus, Gtk.Text):
            return Gdk.EVENT_PROPAGATE

        name = Gdk.keyval_name(keyval)
        if self.space_holding and kind == "keyup":
            self.set_space_holding(False)

        if name in ("Tab", "ISO_Left_Tab", "Return", "KP_Enter"):
            self.on_show_ui()
            self.on_hide_ui_timeout(3)
            self.set_space_holding(False)
            return Gdk.EVENT_PROPAGATE

        accel = Gtk.accelerator_name(keyval, state & Gtk.accelerator_get_default_mod_mask())
        if self.app_has_accel(accel):
            self.set_space_holding(False)
            return Gdk.EVENT_PROPAGATE

        combo = key_combo(keyval, state)
        if not combo:
            return Gdk.EVENT_PROPAGATE

        if kind == "keypress":
            if combo in self.nonrepeat_keys and combo in self.pressed_keys:
                return Gdk.EVENT_STOP
            self.pressed_keys.add(combo)
        else:
            self.pressed_keys.discard(combo)

        if combo == "SPACE":
            self.on_space(kind)
            return Gdk.EVENT_STOP

        self.on_command(kind, combo)
        return Gdk.EVENT_STOP

    def on_space(self, kind: str):
        if kind == "keypress":
            if self.space_pressed:
                return
            self.space_pressed = True
            self.space_source = GLib.timeout_add(SPACE_HOLD_MS, self.on_space_held)
            return
        if self.space_source:
            GLib.source_remove(self.space_source)
            self.space_source = 0
        if not self.space_holding:
            self.on_command("keypress", "SPACE")
        self.space_pressed = False
        self.space_holding = False

    def on_space_held(self):
        self.space_source = 0
        self.set_space_holding(True)
        return GLib.SOURCE_REMOVE

    def set_space_holding(self, hold: bool):
        if hold:
            if self.click_holding:
                return
            self.on_set_targetable(False)
            self.space_holding = True
            self.start_fast_playback()
            return
        self.on_set_targetable(True)
        if self.space_source:
            GLib.source_remove(self.space_source)
            self.space_source = 0
        if self.space_pressed:
            self.space_pressed = False
            self.stop_fast_playback()

    def on_click_pressed(self, gesture, n_press, x, y, button):
        self.scrub_guard.reset()
        if button in ("MBTN_BACK", "MBTN_FORWARD"):
            self.on_command("keypress", button)
            return
        self.on_show_ui()

    def on_click_released(self, gesture, n_press, x, y, button):
        if button in ("MBTN_BACK", "MBTN_FORWARD") or self.is_hovering_ui():
            return
        if self.click_holding:
            return
        if n_press == 2 and button == "MBTN_LEFT":
            self.on_command("keypress", "MBTN_LEFT_DBL")
        elif n_press == 1 and button == "MBTN_RIGHT":
            self.on_toggle_pause()
        elif n_press == 1 and button == "MBTN_MID":
            self.on_command("keypress", button)

    def on_click_hold(self, gesture, x, y):
        if self.space_holding or self.is_hovering_ui():
            return
        self.click_holding = True
        self.start_fast_playback()

    def cancel_click_hold(self, *args):
        if not self.click_holding:
            return
        self.click_holding = False
        self.stop_fast_playback()

    def on_video_scroll(self, controller, dx, dy):
        self.scrub_guard.reset()
        event = controller.get_current_event()
        if event.get_modifier_state() & Gdk.ModifierType.SHIFT_MASK:
            return True
        if event.get_unit() == Gdk.ScrollUnit.SURFACE:
            dy *= 0.1
        self.wheel_y += dy
        if abs(self.wheel_y) < 1:
            return True
        going_up = self.wheel_y < 0
        if event.get_relative_direction() == Gdk.ScrollRelativeDirection.INVERTED:
            going_up = not going_up
        self.wheel_y = 0.0
        names = []
        if event.get_modifier_state() & Gdk.ModifierType.CONTROL_MASK:
            names.append("Ctrl")
        if event.get_modifier_state() & Gdk.ModifierType.ALT_MASK:
            names.append("Alt")
        self.on_command("keypress", "+".join(names + ["WHEEL_UP" if going_up else "WHEEL_DOWN"]))
        return True

    def scroll_step(self, controller, dy: float, multiplier: int) -> float:
        event = controller.get_current_event()
        step = dy if event.get_direction() == Gdk.ScrollDirection.SMOOTH else dy * multiplier
        if event.get_relative_direction() == Gdk.ScrollRelativeDirection.INVERTED:
            step = -step
        return step

    def on_volume_scroll(self, controller, dx, dy):
        volume = int(self.volume_scale_adj.get_value() - self.scroll_step(controller, dy, 5))
        self.volume_scale_adj.set_value(max(0, min(volume, MAX_VOLUME)))
        return True

    def on_progress_pressed(self, *args):
        if self.scrub_guard.begin_scrub(self.is_paused()):
            self.on_set_paused(True)

    def on_progress_released(self, *args):
        if self.scrub_guard.end_scrub():
            self.on_set_paused(False)

    def close(self):
        if self.space_source:
            GLib.source_remove(self.space_source)
            self.space_source = 0
