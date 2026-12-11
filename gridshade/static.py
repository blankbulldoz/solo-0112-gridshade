from pathlib import Path

ASSETS = Path(__file__).resolve().parents[1] / "web"


def asset(path):
    files = {
        "/": ("desk.html", "text/html"), "/gridshade.css": ("gridshade.css", "text/css"),
        "/desk.js": ("desk.js", "text/javascript"), "/transport.js": ("transport.js", "text/javascript"),
        "/canvas.js": ("canvas.js", "text/javascript"), "/volume.js": ("volume.js", "text/javascript"),
        "/trace.js": ("trace.js", "text/javascript"),
    }
    if path in files:
        name, media = files[path]
        return (ASSETS / name).read_bytes(), f"{media}; charset=utf-8"
    return None
