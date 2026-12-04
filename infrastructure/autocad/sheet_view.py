"""A paper-space viewport and caption on a newly allocated layout."""
from math import isclose
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from domain.exceptions import DrawingValidationError


class SheetView(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    kind: Literal["create_sheet"]
    layout: str = Field(pattern=r"^[a-zA-Z0-9 _-]{1,60}$")
    title: str = Field(min_length=1, max_length=100)
    paper_x: float
    paper_y: float
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    model_x: float
    model_y: float
    scale_denominator: float = Field(gt=0)


def create_view(connection, doc, sheet):
    from infrastructure.autocad.revision_edits import _p3

    layout = doc.Layouts.Add(sheet.layout)
    connection.read_com(lambda: setattr(doc, 'ActiveLayout', layout))
    connection.read_com(lambda: setattr(doc, 'ActiveSpace', 0))
    connection.read_com(lambda: setattr(doc, 'MSpace', False))
    paper = connection.read_com(lambda: doc.PaperSpace)
    # AutoCAD can populate a new layout with a floating viewport. Erase only
    # the auto-created floating views on this newly allocated layout.
    connection.send_lisp(doc, '(progn (setq ss (ssget "_X" (list (cons 0 "VIEWPORT") (cons 410 (getvar "CTAB")) (cons -4 ">") (cons 69 1)))) (if ss (repeat (setq i (sslength ss)) (entdel (ssname ss (setq i (1- i)))))) (princ))')
    vp = paper.AddPViewport(_p3(sheet.paper_x, sheet.paper_y), sheet.width, sheet.height)
    vp.Display(True)
    vp.Target = _p3(sheet.model_x, sheet.model_y)
    vp.CustomScale = 1 / sheet.scale_denominator
    vp.DisplayLocked = True
    caption = paper.AddText(sheet.title, _p3(sheet.paper_x-sheet.width/2, sheet.paper_y-sheet.height/2-6), 3)
    return vp.Handle, caption.Handle


def check_view(native, sheet, handles):
    entities = {e["handle"]: e for e in native["paper_space"].get(sheet.layout, [])}
    view, text = [entities.get(h, {}) for h in handles]
    g = view.get("geometry", {})
    values = [*g.get("Center", [])[:2], *g.get("Target", [])[:2], g.get("Width"), g.get("Height"), g.get("CustomScale")]
    required = [sheet.paper_x, sheet.paper_y, sheet.model_x, sheet.model_y, sheet.width, sheet.height, 1/sheet.scale_denominator]
    if (view.get("type") != "AcDbViewport" or not g.get("ViewportOn") or len(values)!=len(required)
        or not all(a is not None and isclose(a,b,abs_tol=1e-6) for a,b in zip(values,required))
        or text.get("geometry",{}).get("TextString") != sheet.title):
        raise DrawingValidationError("Saved sheet differs from the approved viewport or caption.")
