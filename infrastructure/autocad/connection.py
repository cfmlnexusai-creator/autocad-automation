"""COM connection to desktop AutoCAD.

The only module that talks to pywin32. Everything above it sees
`domain.contracts.CadPort`, so replacing COM with the .NET API later does not
touch the application layer.
"""

from __future__ import annotations

from contextlib import contextmanager

import time
from pathlib import Path
from typing import Any

from domain.exceptions import (
    AutoCADBusyError,
    AutoCADConnectionError,
    DrawingSaveError,
    SecurityConfigurationError,
)
from infrastructure.logging.setup import get_logger

log = get_logger("autocad.connection")

#: HRESULTs AutoCAD returns while it is mid-command or still starting up.
_BUSY_HRESULTS = {
    -2147418111,  # 0x80010001 RPC_E_CALL_REJECTED
    -2147417846,  # 0x8001010A RPC_E_SERVERCALL_RETRYLATER
    -2147417851,  # 0x80010105 RPC_E_SERVERFAULT
}


def _is_busy(exc: BaseException) -> bool:
    """True if the call failed because AutoCAD was not ready, not because it was wrong.

    AttributeError is included deliberately: while AutoCAD is mid-command,
    late-bound COM name resolution fails and pywin32 surfaces that as an
    AttributeError rather than a busy HRESULT.
    """
    if isinstance(exc, AttributeError):
        return True
    hresult = getattr(exc, "hresult", None) or (exc.args[0] if exc.args else None)
    return hresult in _BUSY_HRESULTS


def _trusted_entry(path: Path) -> str:
    """TRUSTEDPATHS entry covering a folder and everything under it."""
    return f"{Path(path).resolve()}" + chr(92) + "..."


def _normalise_trusted(entry: str) -> str:
    return entry.strip().rstrip(".").rstrip(chr(92)).rstrip("/").replace("/", chr(92)).lower()


def _path_is_trusted(path: Path, entries: list[str]) -> bool:
    """True when `path` itself, or a parent with a '...' suffix, is trusted."""
    target = str(Path(path).resolve()).lower()
    for entry in entries:
        base = _normalise_trusted(entry)
        if not base:
            continue
        if target == base:
            return True
        if entry.strip().endswith("...") and target.startswith(base + chr(92)):
            return True
    return False


class AutoCadConnection:
    """Attach to a running AutoCAD, or start one. Never closes the user's session."""

    def __init__(
        self,
        progid: str = "AutoCAD.Application",
        visible: bool = True,
        connect_timeout_s: float = 120.0,
        retry_interval_s: float = 1.0,
    ) -> None:
        self.progid = progid
        self.visible = visible
        self.connect_timeout_s = connect_timeout_s
        self.retry_interval_s = retry_interval_s
        self._app: Any | None = None
        self._started_autocad = False

    # -- lifecycle -------------------------------------------------------- #

    def connect(self) -> Any:
        if self._app is not None:
            return self._app

        try:
            import pythoncom
            import win32com.client
        except ImportError as exc:
            raise AutoCADConnectionError(
                "pywin32 is not installed; AutoCAD COM is unavailable.",
            ) from exc

        pythoncom.CoInitialize()

        try:
            app = win32com.client.GetActiveObject(self.progid)
            log.info("attached to running AutoCAD (%s)", self.progid)
        except Exception:
            log.info("no running AutoCAD found, starting %s", self.progid)
            try:
                app = win32com.client.Dispatch(self.progid)
                self._started_autocad = True
            except Exception as exc:
                raise AutoCADConnectionError(
                    f"Could not start AutoCAD via COM ProgID {self.progid!r}. "
                    "Check that desktop AutoCAD is installed and has been run once.",
                    details={"progid": self.progid, "com_error": str(exc)},
                ) from exc

        self._app = app
        self._wait_until_ready()
        self._retry(lambda: setattr(app, "Visible", self.visible))
        return app

    def _wait_until_ready(self) -> None:
        """AutoCAD answers COM before the drawing editor exists; wait for it."""
        deadline = time.monotonic() + self.connect_timeout_s
        last: Exception | None = None
        while time.monotonic() < deadline:
            try:
                _ = self._app.Documents.Count  # type: ignore[union-attr]
                return
            except Exception as exc:
                last = exc
                time.sleep(self.retry_interval_s)
        raise AutoCADConnectionError(
            f"AutoCAD did not become ready within {self.connect_timeout_s:.0f}s. "
            "AutoCAD blocks COM completely while a modal dialog is open -- look at "
            "the AutoCAD window and dismiss it (a licensing prompt, or the "
            "'Security - Unsigned Executable File' prompt).",
            details={"com_error": str(last), "progid": self.progid},
        )

    # -- AutoCAD security settings (read freely, write only on request) ---- #

    def security_state(self, path: Path) -> dict[str, Any]:
        """Report SECURELOAD and whether `path` is trusted. Changes nothing."""
        app = self.connect()
        try:
            trusted = str(
                self._retry(lambda: app.ActiveDocument.GetVariable("TRUSTEDPATHS")) or ""
            )
            secureload = self._retry(lambda: app.ActiveDocument.GetVariable("SECURELOAD"))
        except Exception as exc:
            log.warning("could not read AutoCAD security settings: %s", exc)
            return {"readable": False, "error": str(exc)}

        entries = [e.strip() for e in trusted.split(";") if e.strip()]
        return {
            "readable": True,
            "secureload": secureload,
            "trusted_paths": entries,
            "path_is_trusted": _path_is_trusted(path, entries),
            "wanted_entry": _trusted_entry(path),
        }

    def add_trusted_path(self, path: Path, *, authorized: bool) -> dict[str, Any]:
        """Add one folder to AutoCAD's TRUSTEDPATHS -- only when authorised.

        AutoCAD's SECURELOAD setting shows a modal 'Security - Unsigned
        Executable File' dialog before loading an unsigned .lsp from an
        untrusted folder, and a modal dialog blocks COM entirely, so an
        unattended job waits for a human click rather than failing.

        This is a security setting on the user's machine, so it is never
        changed implicitly: callers must pass ``authorized=True``, which the CLI
        only does for the explicit ``trust-path`` command. The change is
        additive and SECURELOAD itself is left alone.
        """
        if not authorized:
            raise SecurityConfigurationError(
                "Changing AutoCAD trusted paths requires explicit authorisation.",
                details={"path": str(path)},
            )

        state = self.security_state(path)
        if not state.get("readable"):
            raise SecurityConfigurationError(
                "Could not read AutoCAD security settings.", details=state
            )
        if state["path_is_trusted"]:
            return {"changed": False, "trusted_paths": state["trusted_paths"]}

        app = self.connect()
        updated = ";".join(state["trusted_paths"] + [state["wanted_entry"]])
        try:
            self._retry(lambda: app.ActiveDocument.SetVariable("TRUSTEDPATHS", updated))
        except Exception as exc:
            raise SecurityConfigurationError(
                f"Could not update TRUSTEDPATHS: {exc}", details={"path": str(path)}
            ) from exc

        log.warning("added %s to AutoCAD TRUSTEDPATHS (user authorised)", state["wanted_entry"])
        return {
            "changed": True,
            "added": state["wanted_entry"],
            "trusted_paths": updated.split(";"),
        }

    def _retry(self, action, *, timeout_s: float | None = None):
        """Retry a COM call while AutoCAD reports itself busy."""
        deadline = time.monotonic() + (timeout_s or self.connect_timeout_s)
        last: Exception | None = None
        while time.monotonic() < deadline:
            try:
                return action()
            except Exception as exc:
                if not _is_busy(exc):
                    raise
                last = exc
                time.sleep(self.retry_interval_s)
        raise AutoCADBusyError(
            "AutoCAD stayed busy; it is probably waiting for input at the command line.",
            details={"com_error": str(last)},
        )

    # -- documents -------------------------------------------------------- #

    def new_document(self, template: str | None = None) -> Any:
        """Open a fresh drawing. The input file is never opened or modified."""
        app = self.connect()

        def _add():
            if template:
                tpl = Path(template)
                if not tpl.is_file():
                    raise AutoCADConnectionError(
                        "Drawing template not found.", details={"template": str(tpl)}
                    )
                return app.Documents.Add(str(tpl))
            return app.Documents.Add()

        try:
            doc = self._retry(_add)
            # Documents.Add hands back a proxy that cannot resolve its own
            # members until AutoCAD settles, so asking it for .Name directly
            # burns the whole busy timeout and fails a drawing AutoCAD did in
            # fact create. document_name() waits briefly, then lets the active
            # document -- the one just added -- answer instead.
            name = self.document_name(doc)
            # A new drawing becomes active by itself; only force it if it did not.
            if self._retry(lambda: app.ActiveDocument.Name) != name:
                self._retry(lambda: doc.Activate())
            doc = self._retry(lambda: app.ActiveDocument)
        except (AutoCADBusyError, AutoCADConnectionError):
            raise
        except Exception as exc:
            raise AutoCADConnectionError(
                f"Could not open a new drawing: {exc}",
                details={"template": template},
            ) from exc
        log.info("working document: %s", name)
        return doc

    def document_name(self, doc: Any, settle_timeout_s: float = 20.0) -> str:
        """Name of a document, tolerating a just-created one.

        During a cold start the object returned by Documents.Add cannot resolve
        its own members for a while, so a short wait is tried first and the
        active document -- which is the one just added -- answers instead.
        """
        try:
            return str(self._retry(lambda: doc.Name, timeout_s=settle_timeout_s))
        except (AutoCADBusyError, AutoCADConnectionError):
            log.warning("new document did not settle; reading the active document instead")
            return self.active_document_name()

    def active_document_name(self) -> str:
        app = self.connect()
        return str(self._retry(lambda: app.ActiveDocument.Name))

    def read_com(self, action):
        """Run a read-only COM query with the normal busy retry policy."""
        return self._retry(action)

    @contextmanager
    def read_only_document(self, path: Path):
        """Open a source drawing for inspection and close it without saving."""
        documents = self._retry(lambda: self.connect().Documents)
        count = self._retry(lambda: documents.Count)
        opened = [Path(self._retry(lambda: documents.Item(index).FullName)).resolve()
                  for index in range(count)]
        if path in opened:
            raise AutoCADConnectionError("Close this DWG in AutoCAD before inspecting it.")
        try:
            doc = self._retry(lambda: documents.Open(str(path), True))
        except (AutoCADBusyError, AutoCADConnectionError):
            raise
        except Exception as exc:
            raise AutoCADConnectionError(f"Could not open DWG for inspection: {exc}") from exc
        try:
            if not self._retry(lambda: doc.ReadOnly):
                raise AutoCADConnectionError("AutoCAD did not open the DWG read-only.")
            yield doc
        finally:
            self._retry(lambda: doc.Close(False))

    def send_lisp(self, doc: Any, expression: str) -> None:
        """Send one AutoLISP expression to a document's command line.

        SendCommand does not return until AutoCAD finishes the command, so a
        command left active beforehand would make this block indefinitely.
        """
        active = self._retry(lambda: doc.GetVariable("CMDACTIVE"))
        if active:
            raise AutoCADBusyError(
                "AutoCAD already has a command active; press Esc in AutoCAD and retry.",
                details={"CMDACTIVE": active, "CMDNAMES": doc.GetVariable("CMDNAMES")},
            )

        if not expression.endswith("\n"):
            expression += "\n"
        log.info("sendcommand: %s", expression.strip())
        self._retry(lambda: doc.SendCommand(expression))

    def close_document(self, doc: Any) -> None:
        """Close a saved working document so documents do not accumulate.

        Only ever called for the document this adapter created, and only after a
        successful save, so nothing can be lost.
        """
        try:
            self._retry(lambda: doc.Close(False))
            log.info("closed working document")
        except Exception as exc:
            log.warning("could not close working document: %s", exc)

    def save_as(self, doc: Any, path: Path) -> str:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._retry(lambda: doc.SaveAs(str(path)))
        except Exception as exc:
            raise DrawingSaveError(
                f"Could not save drawing: {exc}", details={"path": str(path)}
            ) from exc
        if not path.is_file():
            raise DrawingSaveError(
                "AutoCAD reported success but the DWG file does not exist.",
                details={"path": str(path)},
            )
        log.info("saved %s", path)
        return str(path)
