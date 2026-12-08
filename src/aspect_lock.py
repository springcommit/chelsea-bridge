import ctypes
import os
import struct

from gi.repository import GObject, Gtk

MAXIMIZED = 1
FULLSCREEN = 2
RESIZING = 3
TILED = {5, 6, 7, 8}
POINTER_SIZE = ctypes.sizeof(ctypes.c_void_p)
EVENT_COUNT_OFFSET = 24

ConfigureHandler = ctypes.CFUNCTYPE(
    None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32, ctypes.c_void_p
)
BoundsHandler = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32)


def object_address(gobject) -> int:
    ctypes.pythonapi.PyCapsule_GetPointer.restype = ctypes.c_void_p
    ctypes.pythonapi.PyCapsule_GetPointer.argtypes = [ctypes.py_object, ctypes.c_char_p]
    return ctypes.pythonapi.PyCapsule_GetPointer(gobject.__gpointer__, None)


class MemoryReader:
    def __init__(self):
        self.file = os.open("/proc/self/mem", os.O_RDONLY)

    def close(self):
        os.close(self.file)

    def read(self, address: int, size: int) -> bytes:
        try:
            return os.pread(self.file, size, address)
        except (OSError, OverflowError):
            return b""

    def pointer(self, address: int) -> int:
        data = self.read(address, POINTER_SIZE)
        if len(data) != POINTER_SIZE:
            return 0
        return struct.unpack("P", data)[0]

    def text(self, address: int) -> bytes:
        data = self.read(address, 32)
        return data.split(b"\0")[0] if b"\0" in data else b""


def find_xdg_toplevel(memory: MemoryReader, surface) -> int:
    start = object_address(surface)
    size = GObject.type_query(surface.__gtype__).instance_size
    for address in range(start, start + size, POINTER_SIZE):
        proxy = memory.pointer(address)
        interface = memory.pointer(proxy) if proxy else 0
        name = memory.pointer(interface) if interface else 0
        if name and memory.text(name) == b"xdg_toplevel":
            return proxy
    return 0


def toplevel_states(states: int) -> set:
    size = ctypes.c_size_t.from_address(states).value
    data = ctypes.c_void_p.from_address(states + 2 * POINTER_SIZE).value
    if not size or not data:
        return set()
    return set((ctypes.c_uint32 * (size // 4)).from_address(data))


class AspectLock:
    def __init__(self, window):
        self.window = window
        self.ratio = 0
        self.surface = None
        self.gtk_configure = None
        self.gtk_bounds = None
        self.handler = ConfigureHandler(self.on_configure)
        self.bounds_handler = BoundsHandler(self.on_bounds)
        self.listener = None
        self.bounds = None
        self.drag_start = None
        self.drag_edge = None
        self.last_request = None
        self.last_result = None
        self.min_width = 0
        self.min_height = 0

    def set_ratio(self, ratio: float):
        self.ratio = ratio
        self.last_request = None
        self.last_result = None
        content = self.window.get_content()
        if ratio and content is not None:
            self.min_width = content.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
            self.min_height = content.measure(Gtk.Orientation.VERTICAL, -1)[0]
        surface = self.window.get_surface()
        if ratio and surface is not None and surface is not self.surface:
            self.hook(surface)

    def hook(self, surface):
        if surface.__gtype__.name != "GdkWaylandToplevel":
            return
        memory = MemoryReader()
        try:
            proxy = find_xdg_toplevel(memory, surface)
            if not proxy:
                print("player: could not find the Wayland toplevel, aspect lock is off")
                return
            interface = memory.pointer(proxy)
            event_count = struct.unpack("i", memory.read(interface + EVENT_COUNT_OFFSET, 4))[0]
            gtk_listener = memory.pointer(proxy + POINTER_SIZE)
            gtk_handlers = [memory.pointer(gtk_listener + POINTER_SIZE * index) for index in range(event_count)]
        finally:
            memory.close()
        if not gtk_listener or not all(gtk_handlers):
            return
        self.gtk_configure = ConfigureHandler(gtk_handlers[0])
        self.listener = (ctypes.c_void_p * event_count)(*gtk_handlers)
        self.listener[0] = ctypes.cast(self.handler, ctypes.c_void_p).value
        if event_count > 2:
            self.gtk_bounds = BoundsHandler(gtk_handlers[2])
            self.listener[2] = ctypes.cast(self.bounds_handler, ctypes.c_void_p).value
        ctypes.c_void_p.from_address(proxy + POINTER_SIZE).value = ctypes.addressof(self.listener)
        self.surface = surface

    def on_configure(self, data, toplevel, width, height, states):
        try:
            width, height = self.locked_size(width, height, toplevel_states(states))
        finally:
            self.gtk_configure(data, toplevel, width, height, states)

    def on_bounds(self, data, toplevel, width, height):
        self.bounds = (width, height) if width > 0 and height > 0 else None
        self.gtk_bounds(data, toplevel, width, height)

    def locked_size(self, width: int, height: int, states: set) -> tuple:
        if not self.ratio or width <= 0 or height <= 0:
            self.end_drag()
            return width, height
        if MAXIMIZED in states or FULLSCREEN in states or states & TILED:
            self.end_drag()
            self.last_request = None
            self.last_result = None
            return width, height
        if RESIZING in states:
            result = self.dragged_size(width, height)
        else:
            if abs(width - height * self.ratio) <= 1:
                self.end_drag()
                self.last_request = (width, height)
                self.last_result = (width, height)
                return width, height
            if (width, height) == self.last_request:
                self.end_drag()
                return self.last_result
            start = self.drag_start or self.last_request or (width, height)
            self.end_drag()
            result = self.follow_bigger_change(width, height, start)
        result = self.within_limits(result)
        self.last_request = (width, height)
        self.last_result = result
        return result

    def dragged_size(self, width: int, height: int) -> tuple:
        if self.drag_start is None:
            self.drag_start = (width, height)
        start_width, start_height = self.drag_start
        if self.drag_edge is None:
            if width != start_width and height != start_height:
                self.drag_edge = "corner"
            elif width != start_width:
                self.drag_edge = "left or right"
            elif height != start_height:
                self.drag_edge = "top or bottom"
        if self.drag_edge == "left or right":
            return self.size_from_width(width)
        if self.drag_edge == "top or bottom":
            return self.size_from_height(height)
        return self.follow_bigger_change(width, height, self.drag_start)

    def follow_bigger_change(self, width: int, height: int, start: tuple) -> tuple:
        width_change = abs(width - start[0]) / start[0]
        height_change = abs(height - start[1]) / start[1]
        if width_change >= height_change:
            return self.size_from_width(width)
        return self.size_from_height(height)

    def size_from_width(self, width: int) -> tuple:
        return width, round(width / self.ratio)

    def size_from_height(self, height: int) -> tuple:
        return round(height * self.ratio), height

    def within_limits(self, size: tuple) -> tuple:
        if self.bounds is not None:
            largest_width = min(self.bounds[0], round(self.bounds[1] * self.ratio))
            if size[0] > largest_width:
                size = self.size_from_width(largest_width)
        smallest_width = max(self.min_width, round(self.min_height * self.ratio))
        if size[0] < smallest_width:
            size = self.size_from_width(smallest_width)
        return size

    def end_drag(self):
        self.drag_start = None
        self.drag_edge = None
