"""Document and CAD adapters expose source-local sheets through the ordinary planning tools."""
import json
from pathlib import Path

from domain.exceptions import InputValidationError
from domain.models import FileInspection
from infrastructure.files.base import build_sheet_inspection


class SheetReader:
    def read(self, path):
        try:
            sheets = self.extract(path)
            if not sheets:
                raise ValueError("No readable sheets or entities were found.")
            return sheets
        except InputValidationError:
            raise
        except Exception as exc:
            raise InputValidationError(f"Cannot inspect {path}: {exc}") from exc

    def rows(self, path, sheet=None):
        sheets = self.read(path)
        name = next(iter(sheets)) if sheet is None else sheet
        if name not in sheets:
            raise InputValidationError(f"Unknown sheet {name!r}. Available: {list(sheets)}")
        return sheets[name]

    def sheet_names(self, path):
        return list(self.read(path))

    def inspect(self, path):
        sheets = self.read(path)
        notes = []
        for name, rows in sheets.items():
            if name == "paragraphs" or name.endswith("_text"):
                for number, text in rows[1:7]:
                    notes.append(f"Source excerpt ({name}, line {number}): {text[:400]}")
        return FileInspection(path=str(path), format=self.format, size_bytes=Path(path).stat().st_size,
                              notes=notes, sheets=[build_sheet_inspection(name, rows) for name, rows in sheets.items()])


class WordReader(SheetReader):
    format = "docx"
    suffixes = (".docx",)

    def extract(self, path):
        from docx import Document
        doc = Document(path)
        sheets = {f"table_{i}": [[cell.text for cell in row.cells] for row in table.rows]
                  for i, table in enumerate(doc.tables, 1)}
        paragraphs = [[i, p.text] for i, p in enumerate(doc.paragraphs, 1) if p.text.strip()]
        if paragraphs:
            sheets["paragraphs"] = [["paragraph", "text"], *paragraphs]
        if doc.inline_shapes:
            raise ValueError("Embedded drawings need separate reference inputs for geometry inspection.")
        return sheets


class LegacyExcelReader(SheetReader):
    format = "xls"
    suffixes = (".xls",)

    def extract(self, path):
        import xlrd
        import re
        book = xlrd.open_workbook(path, on_demand=True, formatting_info=True)

        def value(cell):
            if cell.ctype == xlrd.XL_CELL_ERROR:
                raise ValueError(f"Workbook contains an Excel error: {xlrd.error_text_from_code.get(cell.value)}")
            if cell.ctype == xlrd.XL_CELL_NUMBER:
                code = book.format_map[book.xf_list[cell.xf_index].format_key].format_str
                if re.fullmatch(r"0{2,}", code) and cell.value.is_integer():
                    return f"{int(cell.value):0{len(code)}d}"
            return cell.value
        try:
            return {sheet.name: [[value(c) for c in sheet.row(i)] for i in range(sheet.nrows)] for sheet in book.sheets()}
        finally:
            book.release_resources()


class PdfReader(SheetReader):
    format = "pdf"
    suffixes = (".pdf",)

    def extract(self, path):
        import pymupdf
        sheets = {}
        with pymupdf.open(path) as doc:
            for i, page in enumerate(doc, 1):
                words = page.get_text("words")
                paths = page.get_drawings()
                if page.get_image_info():
                    from tempfile import TemporaryDirectory
                    with TemporaryDirectory() as folder:
                        image = Path(folder) / "page.png"
                        scale = min(2, 3000 / max(page.rect.width, page.rect.height))
                        page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).save(image)
                        ocr = RasterReader().extract(image)["unverified_ocr_pixels"]
                        sheets[f"page_{i}_unverified_ocr"] = ocr
                if words:
                    sheets[f"page_{i}_text"] = [["line", "text"], *[
                        [n, line] for n, line in enumerate(page.get_text("text", sort=True).splitlines(), 1)
                        if line.strip()]]
                    sheets[f"page_{i}_words"] = [["x0_pt", "y0_pt", "x1_pt", "y1_pt", "text", "block", "line", "word"], *map(list, words)]
                if paths:
                    sheets[f"page_{i}_paths"] = [["path", "segment", "kind", "page_coordinates_pt"], *[
                        [j, k, item[0], json.dumps([list(v) if hasattr(v, "__iter__") else v for v in item[1:]], default=str)]
                        for j, shape in enumerate(paths, 1) for k, item in enumerate(shape["items"], 1)]]
        return sheets


class DwgReader(SheetReader):
    format = "dwg"
    suffixes = (".dwg",)

    def extract(self, path):
        from config.settings import Settings
        from infrastructure.autocad.dwg_inspector import inspect_dwg
        native = inspect_dwg(Path(path), Settings.load())
        def entity_rows(items):
            return [["handle", "type", "layer", "geometry", "unreadable"], *[
                [e["handle"], e["type"], e["layer"], json.dumps(e["geometry"]), json.dumps(e["unreadable_properties"])]
                for e in items]]
        return {"drawing": [["property", "value"], ["INSUNITS", native["insunits"]]],
                "model_space": entity_rows(native["model_space"]),
                **{f"layout_{k}": entity_rows(v) for k, v in native["paper_space"].items()},
                **{f"block_{k}": entity_rows(v) for k, v in native["block_definitions"].items()}}


class DxfReader(SheetReader):
    format = "dxf"
    suffixes = (".dxf",)

    def extract(self, path):
        import ezdxf
        from ezdxf.lldxf.tagwriter import TagCollector
        document = ezdxf.readfile(path)
        sheets = {"drawing": [["property", "value"], ["INSUNITS", document.units]]}
        for block in document.blocks:
            rows = [["handle", "type", "layer", "dxf_group_codes"]]
            for entity in block:
                tags = TagCollector.dxftags(entity, dxfversion=document.dxfversion)
                rows.append([entity.dxf.handle, entity.dxftype(), entity.dxf.get("layer", "0"),
                             json.dumps([(t.code, t.value) for t in tags], default=str)])
            sheets[block.name] = rows
        return sheets
class RasterReader(SheetReader):
    format = "image"
    suffixes = (".png", ".jpg", ".jpeg")

    def extract(self, path):
        import subprocess
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-File",
             str(Path(__file__).with_name("windows_ocr.ps1")), str(Path(path).resolve())],
            capture_output=True, timeout=40, encoding="utf-8", errors="replace",
        )
        if result.returncode:
            raise ValueError(f"Windows OCR failed: {result.stderr[:500]}")
        words = json.loads(result.stdout)
        if not words:
            raise ValueError("No readable annotations. Supply confirmed dimensions and geometric relationships.")
        return {"unverified_ocr_pixels": [["text", "left_px", "top_px", "width_px", "height_px"],
                *[[w[key] for key in ("text", "x", "y", "width", "height")] for w in words]]}
