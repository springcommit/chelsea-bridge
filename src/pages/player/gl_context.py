import ctypes
import locale
import sys

locale.setlocale(locale.LC_NUMERIC, "C")
import mpv

GL_VIEWPORT = 0x0BA2
GL_FRAMEBUFFER_BINDING = 0x8CA6

EPOXY_NAMES = {"linux": "libepoxy.so.0", "darwin": "libepoxy.0.dylib", "win32": "libepoxy-0.dll"}
MACOS_OPENGL = "/System/Library/Frameworks/OpenGL.framework/OpenGL"
WGL_FAILURES = (0, 1, 2, 3, -1)


def load_gl_function(name: str, restype, argtypes):
    library = ctypes.CDLL(EPOXY_NAMES.get(sys.platform, "libepoxy.so.0"))
    pointer = ctypes.c_void_p.in_dll(library, f"epoxy_{name}")
    return ctypes.CFUNCTYPE(restype, *argtypes)(pointer.value)


def windows_loader():
    opengl = ctypes.WinDLL("opengl32")
    wgl_lookup = opengl.wglGetProcAddress
    wgl_lookup.restype = ctypes.c_void_p
    wgl_lookup.argtypes = [ctypes.c_char_p]
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetModuleHandleW.restype = ctypes.c_void_p
    kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
    kernel32.GetProcAddress.restype = ctypes.c_void_p
    kernel32.GetProcAddress.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    module = kernel32.GetModuleHandleW("opengl32")

    def lookup(name: bytes):
        address = wgl_lookup(name)
        if address in WGL_FAILURES or address is None:
            address = kernel32.GetProcAddress(module, name)
        return address

    return lookup


def macos_loader():
    opengl = ctypes.CDLL(MACOS_OPENGL)

    def lookup(name: bytes):
        try:
            return ctypes.cast(getattr(opengl, name.decode()), ctypes.c_void_p).value
        except AttributeError:
            return None

    return lookup


def proc_address_loader(context):
    if sys.platform == "win32":
        return windows_loader()
    if sys.platform == "darwin":
        return macos_loader()
    uses_glx = "GLX" in type(context).__name__
    candidates = [("libGL.so.1", "glXGetProcAddressARB")] if uses_glx else []
    candidates += [("libEGL.so.1", "eglGetProcAddress"), ("libGL.so.1", "glXGetProcAddressARB")]
    for library_name, function_name in candidates:
        try:
            function = getattr(ctypes.CDLL(library_name), function_name)
        except (OSError, AttributeError):
            continue
        function.restype = ctypes.c_void_p
        function.argtypes = [ctypes.c_char_p]
        return function
    raise RuntimeError("No OpenGL loader found")


def display_params(widget) -> dict:
    display = widget.get_display()
    gtype = display.__gtype__.name
    functions = {
        "GdkWaylandDisplay": ("gdk_wayland_display_get_wl_display", "wl_display"),
        "GdkX11Display": ("gdk_x11_display_get_xdisplay", "x11_display"),
    }
    if gtype not in functions:
        return {}
    function_name, param = functions[gtype]
    try:
        ctypes.pythonapi.PyCapsule_GetPointer.restype = ctypes.c_void_p
        ctypes.pythonapi.PyCapsule_GetPointer.argtypes = [ctypes.py_object, ctypes.c_char_p]
        pointer = ctypes.pythonapi.PyCapsule_GetPointer(display.__gpointer__, None)
        function = getattr(ctypes.CDLL("libgtk-4.so.1"), function_name)
        function.restype = ctypes.c_void_p
        function.argtypes = [ctypes.c_void_p]
        native = function(pointer)
    except (OSError, AttributeError, ValueError) as error:
        print(f"player: could not get the native display: {error}")
        return {}
    return {param: native} if native else {}
