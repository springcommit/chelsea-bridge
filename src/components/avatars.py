import asyncio

from gi.repository import Gdk, Gio, GLib


def load_avatar(avatar, url: str):
    avatar.set_custom_image(None)
    if not url:
        return None
    if url.startswith("file://"):
        try:
            avatar.set_custom_image(Gdk.Texture.new_from_file(Gio.File.new_for_uri(url)))
        except GLib.Error as error:
            print(f"avatar {url}: {error.message}")
        return None

    async def load():
        try:
            avatar.set_custom_image(
                await Gio.Application.get_default().images.getPaintable(url, max_width=128, max_height=128)
            )
        except Exception as error:
            print(f"avatar {url}: {error}")

    return asyncio.create_task(load())
