;;; ------------------------------------------------------------------
;;; AI CAD library loader.
;;;
;;; Python sets *AI-CAD-DIR* (with a trailing forward slash) and loads this
;;; file. The library never calls Python, OpenAI or MCP: it reads a request
;;; file and writes a response file, nothing more.
;;; ------------------------------------------------------------------

(vl-load-com)

(setq *AI-CAD-VERSION* "0.2.0")

(if (not *AI-CAD-DIR*) (setq *AI-CAD-DIR* ""))

(defun ai:load-file (rel / full)
  (setq full (strcat *AI-CAD-DIR* rel))
  (if (findfile full)
    (load full)
    (progn (princ (strcat "\nAI-CAD: MISSING LIBRARY FILE " full)) nil)))

(foreach f '("utilities/coordinates.lsp"
             "utilities/validation.lsp"
             "utilities/error_handler.lsp"
             "utilities/json.lsp"
             "core/layers.lsp"
             "core/entities.lsp"
             "core/annotations.lsp"
             "core/dimensions.lsp"
             "core/hatches.lsp"
             "core/blocks.lsp"
             "core/runner.lsp")
  (ai:load-file f))

(princ (strcat "\nAI CAD library " *AI-CAD-VERSION* " loaded."))
(princ)
