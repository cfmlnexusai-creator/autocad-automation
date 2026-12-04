"""Compare a saved pile-cap detail to its raw authored JSON, then render a preview."""
from __future__ import annotations

import json
import math
from collections import Counter


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def source_checks(source, model, response):
    """Build an independent expected inventory, without the compiler or the AI plan."""
    actual = model["model_space"]
    expected = []
    issues = []

    def offset(point, origin):
        return tuple(a + b for a, b in zip(point, origin, strict=True))

    def add(kind, layer, geometry):
        expected.append((kind, layer, geometry))

    def rect(layer, origin, corner, size):
        x, y = offset(corner, origin)
        w, h = size
        add("AcDbPolyline", layer, ((x, y, x+w, y, x+w, y+h, x, y+h), True, [0] * 4))

    def text(layer, value, at, height, alignment=10):
        add("AcDbText", layer, (at, value, height, alignment))

    def wire(layer, points, closed, bulges):
        add("AcDbPolyline", layer, (
            tuple(value for p in points for value in p), closed, bulges,
        ))

    def circle(layer, center, radius):
        add("AcDbCircle", layer, (center, radius))

    def read_echoes():
        for item in response["results"]:
            for entity in item["entities"]:
                if entity["entity_type"] == "DIMENSION":
                    yield entity["handle"].upper(), entity["geometry"]

    dimension_echoes = dict(read_echoes())
    marks = {}
    for view in source["views"]:
        origin = view["origin"]
        m = view["members"]
        cap = m["cap"]
        cover = m["cover"]
        x,y = offset(cap["corner"],origin)
        w,h = cap["size"]
        if slab := m.get("slab"):
            left,right = x-slab["left_extension"],x+w+slab["right_extension"]
            bottom = y+h-slab["thickness"]
            pts = [(x,y),(x+w,y),(x+w,bottom),(right,bottom),(right,y+h),(left,y+h),(left,bottom),(x,bottom)]
            wire(m["cap_layer"],pts,True,[0]*8)
        else:
            rect(m["cap_layer"], origin, cap["corner"], cap["size"])
        rect(m["column_layer"], origin, m["column"]["corner"], m["column"]["size"])
        rect(view["cover_layer"], origin,
             [c + cover for c in cap["corner"]], [s - 2 * cover for s in cap["size"]])
        for pier in m.get("pile_sections", []):
            if m.get("show_pile_break"):
                x,y = offset(pier["corner"],origin)
                w,h = pier["size"]
                wire(m["pile_layer"],[(x,y+h),(x,y),(x+w/2,y),(x+w,y),(x+w,y+h)],False,[0,.5,-.5,0])
            else:
                rect(m["pile_layer"], origin, pier["corner"], pier["size"])
        for pile in m["piles"]:
            circle(m["pile_layer"], offset(pile["center"], origin), pile["diameter"] / 2)
        for group in m["groups"]:
            marks[group["mark"]] = group
            for i in range(group["count"]):
                points = [offset(offset(point, origin), [axis * i for axis in group["step"]])
                          for point in group["path"]]
                bulges = group["bulges"]
                if bulges is None:
                    bulges = [0] * (len(points) if group["closed"] else len(points) - 1)
                wire(group["layer"], points, group["closed"], bulges)
            text(m["callout_layer"], group["callout"], offset(group["callout_at"], origin),
                 m["callout_height"], 9)
        for lead in view["leaders"]:
            if view.get("automatic_leader_routing"):
                # Independently constrain attachment and landing using the ORIGINAL
                # source, without consulting the router's choice of route.
                group = next(g for g in m["groups"] if g["mark"] == lead["mark"])
                anchors = [offset(p, origin) for p in group["path"]]
                landing = offset(lead["vertices"][-1], origin)
                candidates = [e["geometry"]["Coordinates"] for e in actual
                              if e["type"]=="AcDbLeader" and e["layer"]==m["callout_layer"]]
                matches = [c for c in candidates if any(math.dist(c[:2],a)<=.001 for a in anchors) and math.dist(c[-3:-1],landing)<=.001]
                if len(matches)==1:
                    add("AcDbLeader", m["callout_layer"], tuple(matches[0]))
                else:
                    issues.append(f"Leader {lead['mark']} has no unique saved bar attachment and landing")
                continue
            add("AcDbLeader", m["callout_layer"], tuple(
                coordinate for point in lead["vertices"]
                for coordinate in (*offset(point, origin), 0.0)
            ))
        for dim in view["dimensions"]:
            start = offset(dim["start"], origin)
            end = offset(dim["end"], origin)
            line = offset(dim["dim_line"], origin)
            axis = 0 if dim["kind"] == "linear_vertical" else 1
            add("AcDbRotatedDimension", view["dimension_layer"],
                (math.dist(start, end), dim["kind"], start, end, axis, line[axis],
                 (start[1-axis] + end[1-axis]) / 2))
        for marker in view["markers"]:
            a, b = offset(marker["start"], origin), offset(marker["end"], origin)
            add("AcDbLine", view["marker_layer"], (a, b))
            for at in (a, b):
                circle(view["marker_layer"], at, marker["radius"])
                text(view["marker_layer"], marker["text"], at, m["callout_height"])
        text(source["notes_layer"], view["heading"], offset(view["heading_at"], origin),
             m["callout_height"])
    for diagram in source["diagrams"]:
        bar = marks[diagram["mark"]]
        x0, y0 = (min(values) for values in zip(*bar["path"]))
        points = [offset(((x-x0) * diagram["scale"], (y-y0) * diagram["scale"]), diagram["origin"])
                  for x, y in bar["path"]]
        wire(source["diagrams_layer"], points, bar["closed"],
             bar["bulges"] if bar["bulges"] is not None else [0] * (
                 len(points) if bar["closed"] else len(points) - 1))
        text(source["notes_layer"], diagram["label"], diagram["label_at"],
             source["views"][0]["members"]["callout_height"], 9)
    for note in source["notes"]:
        text(source["notes_layer"], note["text"], note["position"], note["height"])
    for layer in source["layers"]:
        if model["layer_linetypes"].get(layer["name"], "").casefold() != layer["linetype"].casefold():
            issues.append(f'{layer["name"]} linetype differs from {layer["linetype"]}')
    if model["insunits"] != 4:
        issues.append("DWG does not declare mm")

    def close(a, b):
        if isinstance(a, (list, tuple)):
            return isinstance(b, (list, tuple)) and len(a) == len(b) and all(
                close(x, y) for x, y in zip(a, b))
        if isinstance(a, bool) or not isinstance(a, (int, float)):
            return a == b
        return isinstance(b, (int, float)) and abs(a-b) <= .001

    def signature(entity, target):
        g = entity["geometry"]
        kind = entity["type"]
        if kind == "AcDbPolyline":
            return g["Coordinates"], g["Closed"], g["Bulges"]
        if kind == "AcDbText":
            return g["TextAlignmentPoint"][:2], g["TextString"], g["Height"], g["Alignment"]
        if kind == "AcDbCircle":
            return g["Center"][:2], g["Radius"]
        if kind == "AcDbLine":
            return g["StartPoint"][:2], g["EndPoint"][:2]
        if kind == "AcDbLeader":
            return g["Coordinates"]
        if kind == "AcDbRotatedDimension":
            # COM provides the independent saved measurement and text position.
            # The handle links them to the actual DXF endpoints and definition point.
            receipt = dimension_echoes.get(entity["handle"].upper(), {})
            a, b = receipt.get("extension_1"), receipt.get("extension_2")
            axis = target[4]
            q = receipt.get("definition_point")
            return (g["Measurement"], receipt.get("kind"), a, b, axis,
                    q[axis] if q else None, g["TextPosition"][1-axis])
        return None

    pool = list(actual)
    for kind, layer, geometry in expected:
        match = next((i for i, e in enumerate(pool) if e["type"] == kind
                      and e["layer"].casefold() == layer.casefold()
                      and close(geometry, signature(e, geometry))), None)
        if match is None:
            issues.append(f"Missing or incorrect {kind} on {layer}: {str(geometry)[:155]}")
        else:
            pool.pop(match)
    if pool:
        issues.append(f'Unexpected or mismatched saved entities: {dict(Counter(e["type"] for e in pool))}')
    return {"passed": not issues, "issues": issues, "entities_verified": len(actual) - len(pool),
            "expected_entities": len(expected), "entity_types": dict(Counter(e["type"] for e in actual)),
            "insunits": model["insunits"], "layers_verified": len(source["layers"])}


def render_preview(model, response, path):
    """Render native DWG readback in WCS; dimensions use handle-linked DXF data."""
    import html

    colors = {"S-CAP": "#edf3f8", "S-COL": "#FFFFFF", "S-COVER": "#9aabbc",
              "S-PILES": "#93a5b8", "S-TOP-X": "#5add9a", "S-TOP-Y": "#66c6ed",
              "S-BOT-X": "#ff8f82", "S-BOT-Y": "#d1a4fa", "S-SIDE": "#7f9ffc",
              "S-SHEAR": "#f7d876", "A-SECTION": "#82aafa", "A-DIMS": "#a8bdd1"}
    records = model["model_space"]
    dims = {e["handle"].upper(): e["geometry"] for row in response["results"]
            for e in row["entities"] if e["entity_type"] == "DIMENSION"}
    # The source is already bounded by the verifier, but text and circles
    # contribute extents beyond their anchor coordinates.
    xs, ys = [], []

    def observe(p, extent=0):
        xs.extend((p[0]-extent,p[0]+extent))
        ys.extend((p[1]-extent,p[1]+extent))

    paths, labels = [], []

    def point(p):
        observe(p)
        return f"{p[0]:.6g} {-p[1]:.6g}"

    def stroke(points, color, dashed="", width=12, closed=False, bulges=None):
        commands = [f"M {point(points[0])}"]
        pairs = list(zip(points, points[1:] + (points[:1] if closed else [])))
        for i,(a,b) in enumerate(pairs):
            bend = bulges[i] if bulges else 0
            if bend:
                radius = math.dist(a,b) * (1+bend*bend) / (4*abs(bend))
                commands.append(f'A {radius:.6g} {radius:.6g} 0 {int(abs(bend)>1)} {int(bend<0)} {point(b)}')
            else:
                commands.append(f"L {point(b)}")
        if closed:
            commands.append("Z")
        paths.append(f'<path d="{" ".join(commands)}" fill="none" stroke="{color}" '
                     f'stroke-width="{width}" {dashed}/>')

    def label(at, value, height, color, left=False):
        observe(at)
        labels.append(f'<text x="{at[0]}" y="{-at[1]}" fill="{color}" '
                      f'text-anchor="{"start" if left else "middle"}" dominant-baseline="central" '
                      f'font-size="{height*1.20}">{html.escape(value)}</text>')

    for entry in records:
        g, k, layer = entry["geometry"], entry["type"], entry["layer"]
        color = colors.get(layer, "#e4edf7")
        ltype = model["layer_linetypes"].get(layer, "").casefold()
        dashed = 'stroke-dasharray="65 42"' if ltype == "hidden" else (
            'stroke-dasharray="110 38 25 38"' if ltype == "center" else "")
        if k == "AcDbPolyline":
            c = g["Coordinates"]
            stroke(list(zip(c[::2],c[1::2])),color,dashed,
                   width=20 if layer in ("S-CAP","S-COL") else 11,
                   closed=g["Closed"],bulges=g["Bulges"])
        elif k == "AcDbCircle":
            x, y = g["Center"][:2]
            r = g["Radius"]
            observe((x, y), r)
            paths.append(f'<circle cx="{x}" cy="{-y}" r="{r}" fill="none" stroke="{color}" '
                         f'stroke-width="12" {dashed}/>')
        elif k == "AcDbLine":
            stroke([g["StartPoint"][:2],g["EndPoint"][:2]],color,dashed)
        elif k == "AcDbLeader":
            c = g["Coordinates"]
            ps = list(zip(c[::3],c[1::3]))
            stroke(ps,color,width=9)
            a,b=ps[:2]; direction=math.atan2(b[1]-a[1],b[0]-a[0])
            tip=[a]+[(a[0]+95*math.cos(direction+s),a[1]+95*math.sin(direction+s))
                     for s in (.24,-.24)]
            paths.append(f'<path d="M {point(tip[0])} L {point(tip[1])} L {point(tip[2])} Z" fill="{color}"/>')
        elif k == "AcDbText":
            at = g["TextAlignmentPoint"]
            bounds = g.get("BoundingBox")
            if bounds:
                observe(bounds[0]);observe(bounds[1])
            label(at,g["TextString"],g["Height"],color,g["Alignment"]==9)
        elif k == "AcDbRotatedDimension":
            d = dims[entry["handle"].upper()]
            a, b, p = d["extension_1"], d["extension_2"], d["definition_point"]
            vertical = d["kind"] == "linear_vertical"
            c, e = [(p[0],q[1]) if vertical else (q[0],p[1]) for q in (a,b)]
            for x,y in ((a,c),(b,e),(c,e)):
                stroke([x,y],color,width=7)
            value = g.get("TextOverride") or f'{g["Measurement"]:.0f}'
            label(g["TextPosition"],value,85,color)
    border=300
    coordinates=(min(xs)-border,-max(ys)-border,max(xs)-min(xs)+2*border,max(ys)-min(ys)+2*border)
    view=" ".join(map(str,coordinates))
    path.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" width="2200" height="1450" viewBox="{view}">'
                    f'<rect x="{coordinates[0]}" y="{coordinates[1]}" width="{coordinates[2]}" '
                    f'height="{coordinates[3]}" fill="#101b28"/><g font-family="Arial, sans-serif">'
                    + "".join(paths+labels) + "</g></svg>",encoding="utf-8")
