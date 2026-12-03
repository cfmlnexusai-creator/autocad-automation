"""Render an outline-only preview when every saved entity has a supported projection."""
from pathlib import Path


def outline_preview(native, destination: Path):
    shapes = []
    xs, ys = [], []

    def observe(x, y):
        xs.append(x)
        ys.append(-y)
        return f"{x},{-y}"

    for entity in native["model_space"]:
        data = entity["geometry"]
        if entity["type"] == "AcDbCircle":
            x, y = data["Center"][:2]
            r = data["Radius"]
            observe(x-r, y-r)
            observe(x+r, y+r)
            shapes.append(f'<circle cx="{x}" cy="{-y}" r="{r}"/>')
        elif entity["type"] == "AcDbLine":
            pts = " ".join(observe(*data[k][:2]) for k in ("StartPoint", "EndPoint"))
            shapes.append(f'<polyline points="{pts}"/>')
        elif entity["type"] == "AcDbPolyline" and not any(data["Bulges"]):
            coords = data["Coordinates"]
            tag = "polygon" if data["Closed"] else "polyline"
            pts = " ".join(observe(x,y) for x,y in zip(coords[::2],coords[1::2]))
            shapes.append(f'<{tag} points="{pts}"/>')
        else:
            return False
    if not xs:
        return False
    width, height = max(xs)-min(xs), max(ys)-min(ys)
    margin = max(width, height, 1)*0.05
    box = f"{min(xs)-margin} {min(ys)-margin} {width+2*margin} {height+2*margin}"
    destination.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{box}">'
                           f'<g fill="none" stroke="#174363" stroke-width="{margin/22}">'
                           + "".join(shapes) + "</g></svg>", encoding="utf-8")
    return True
