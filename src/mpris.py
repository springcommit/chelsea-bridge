from typing import Protocol

from gi.repository import Gio, GLib

from .core.constants import APPLICATION_ID, NAME

PLAYER_INTERFACE = "org.mpris.MediaPlayer2.Player"
OBJECT_PATH = "/org/mpris/MediaPlayer2"

INTERFACE_XML = """
<node>
  <interface name='org.mpris.MediaPlayer2'>
    <method name='Raise'/>
    <method name='Quit'/>
    <property name='Identity' type='s' access='read'/>
    <property name='DesktopEntry' type='s' access='read'/>
    <property name='CanQuit' type='b' access='read'/>
    <property name='CanRaise' type='b' access='read'/>
    <property name='HasTrackList' type='b' access='read'/>
    <property name='SupportedUriSchemes' type='as' access='read'/>
    <property name='SupportedMimeTypes' type='as' access='read'/>
  </interface>
  <interface name='org.mpris.MediaPlayer2.Player'>
    <method name='Next'/>
    <method name='Previous'/>
    <method name='Pause'/>
    <method name='PlayPause'/>
    <method name='Stop'/>
    <method name='Play'/>
    <method name='Seek'><arg direction='in' name='Offset' type='x'/></method>
    <method name='SetPosition'>
      <arg direction='in' name='TrackId' type='o'/>
      <arg direction='in' name='Position' type='x'/>
    </method>
    <signal name='Seeked'><arg name='Position' type='x'/></signal>
    <property name='PlaybackStatus' type='s' access='read'/>
    <property name='Metadata' type='a{sv}' access='read'/>
    <property name='Position' type='x' access='read'/>
    <property name='Volume' type='d' access='readwrite'/>
    <property name='CanGoNext' type='b' access='read'/>
    <property name='CanGoPrevious' type='b' access='read'/>
    <property name='CanPlay' type='b' access='read'/>
    <property name='CanPause' type='b' access='read'/>
    <property name='CanSeek' type='b' access='read'/>
    <property name='CanControl' type='b' access='read'/>
  </interface>
</node>
"""

NODE_INFO = Gio.DBusNodeInfo.new_for_xml(INTERFACE_XML)


class PlayerController(Protocol):
    @property
    def is_paused(self) -> bool: ...

    @property
    def title(self) -> str: ...

    @property
    def album(self) -> str: ...

    @property
    def duration(self) -> float: ...

    @property
    def position(self) -> float: ...

    @property
    def volume(self) -> float: ...

    @property
    def can_go_next(self) -> bool: ...

    @property
    def can_go_previous(self) -> bool: ...

    def play(self) -> None: ...

    def pause(self) -> None: ...

    def toggle_pause(self) -> None: ...

    def stop(self) -> None: ...

    def go_next(self) -> None: ...

    def go_previous(self) -> None: ...

    def seek_relative(self, seconds: float) -> None: ...

    def seek_absolute(self, seconds: float) -> None: ...

    def set_volume(self, fraction: float) -> None: ...


class MPRIS:
    def __init__(self, raise_window, quit_app, connect_bus: bool = True):
        self.raise_window = raise_window
        self.quit_app = quit_app
        self.controller: PlayerController | None = None
        self.connection = None
        self.name_id = 0
        self.object_ids = []
        if connect_bus:
            Gio.bus_get(Gio.BusType.SESSION, None, self.on_bus)

    def on_bus(self, source, result):
        try:
            self.connection = Gio.bus_get_finish(result)
        except GLib.Error as error:
            print(f"mpris: no session bus: {error.message}")
            return
        GLib.idle_add(self.register)

    def register(self):
        try:
            for interface in NODE_INFO.interfaces:
                reg_id = self.connection.register_object_with_closures2(
                    OBJECT_PATH, interface, self.on_method_call, self.on_get_property, self.on_set_property)
                self.object_ids.append(reg_id)
            self.name_id = Gio.bus_own_name_on_connection(
                self.connection, f"org.mpris.MediaPlayer2.{APPLICATION_ID}",
                Gio.BusNameOwnerFlags.NONE, None, None)
        except Exception as error:
            print(f"mpris: registering failed: {error}")
        return GLib.SOURCE_REMOVE

    def attach(self, controller: PlayerController):
        self.controller = controller
        self.update()

    def detach(self, controller: PlayerController):
        if self.controller is controller:
            self.controller = None
            self.update()

    def close(self):
        if self.connection is not None:
            for reg_id in self.object_ids:
                self.connection.unregister_object(reg_id)
            self.object_ids.clear()
        if self.name_id:
            Gio.bus_unown_name(self.name_id)
            self.name_id = 0

    def status(self) -> str:
        if self.controller is None:
            return "Stopped"
        return "Paused" if self.controller.is_paused else "Playing"

    def metadata(self) -> GLib.Variant:
        controller = self.controller
        if controller is None:
            return GLib.Variant("a{sv}", {})
        values = {
            "mpris:trackid": GLib.Variant("o", "/org/mpris/MediaPlayer2/Track/0"),
            "mpris:length": GLib.Variant("x", int(controller.duration * 1_000_000)),
            "xesam:title": GLib.Variant("s", controller.title or NAME),
        }
        if controller.album:
            values["xesam:album"] = GLib.Variant("s", controller.album)
        return GLib.Variant("a{sv}", values)

    def changed(self, values: dict):
        if self.connection is None:
            return
        self.connection.emit_signal(
            None, OBJECT_PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
            GLib.Variant("(sa{sv}as)", (PLAYER_INTERFACE, values, [])))

    def update(self):
        controller = self.controller
        self.changed({
            "PlaybackStatus": GLib.Variant("s", self.status()),
            "Metadata": self.metadata(),
            "CanGoNext": GLib.Variant("b", bool(controller and controller.can_go_next)),
            "CanGoPrevious": GLib.Variant("b", bool(controller and controller.can_go_previous)),
        })

    def seeked(self):
        controller = self.controller
        if self.connection is None or controller is None:
            return
        self.connection.emit_signal(None, OBJECT_PATH, PLAYER_INTERFACE, "Seeked",
                                    GLib.Variant("(x)", (int(controller.position * 1_000_000),)))

    def on_method_call(self, connection, sender, path, interface, method, params, invocation):
        invocation.return_value(None)
        GLib.idle_add(self.handle_method, method, params)

    def handle_method(self, method, params):
        controller = self.controller
        if method == "Raise":
            self.raise_window()
        elif method == "Quit":
            self.quit_app()
        elif controller is not None:
            if method == "PlayPause":
                controller.toggle_pause()
            elif method == "Pause":
                controller.pause()
            elif method == "Play":
                controller.play()
            elif method == "Next":
                controller.go_next()
            elif method == "Previous":
                controller.go_previous()
            elif method == "Stop":
                controller.stop()
            elif method == "Seek":
                controller.seek_relative(params.get_child_value(0).get_int64() / 1_000_000)
                self.seeked()
            elif method == "SetPosition":
                controller.seek_absolute(params.get_child_value(1).get_int64() / 1_000_000)
                self.seeked()
        return GLib.SOURCE_REMOVE

    def on_get_property(self, connection, sender, path, interface, prop):
        controller = self.controller
        if interface == "org.mpris.MediaPlayer2":
            values = {
                "Identity": GLib.Variant("s", NAME),
                "DesktopEntry": GLib.Variant("s", APPLICATION_ID),
                "CanQuit": GLib.Variant("b", True),
                "CanRaise": GLib.Variant("b", True),
                "HasTrackList": GLib.Variant("b", False),
                "SupportedUriSchemes": GLib.Variant("as", []),
                "SupportedMimeTypes": GLib.Variant("as", []),
            }
            return values.get(prop)
        if prop == "PlaybackStatus":
            return GLib.Variant("s", self.status())
        if prop == "Metadata":
            return self.metadata()
        if prop == "Position":
            return GLib.Variant("x", int((controller.position if controller else 0) * 1_000_000))
        if prop == "Volume":
            return GLib.Variant("d", controller.volume if controller else 1.0)
        if prop == "CanGoNext":
            return GLib.Variant("b", bool(controller and controller.can_go_next))
        if prop == "CanGoPrevious":
            return GLib.Variant("b", bool(controller and controller.can_go_previous))
        if prop in ("CanPlay", "CanPause", "CanSeek", "CanControl"):
            return GLib.Variant("b", controller is not None)
        return None

    def on_set_property(self, connection, sender, path, interface, prop, value):
        controller = self.controller
        if controller is not None and prop == "Volume":
            controller.set_volume(value.get_double())
            return True
        return False
