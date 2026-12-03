;;; ------------------------------------------------------------------
;;; AI CAD library -- batch runner. The single entry point Python calls.
;;;
;;;   (ai:run-file "<request.lsp>" "<response.json>")
;;;
;;; The request is one s-expression per line, read natively. One request
;;; carries a whole drawing, so a 200-entity plan costs one COM round trip
;;; rather than 200. The response is written to a .tmp name and renamed, so
;;; Python never reads a half-written file.
;;;
;;; This file contains no drawing logic and no knowledge of what kind of
;;; drawing is being produced: it dispatches primitives and reports results.
;;; ------------------------------------------------------------------

(defun ai:dispatch (op / kind)
  (setq kind (cdr (assoc "op" op)))
  (cond
    ((= kind "create_layer")
     (ai:create-layer (cdr (assoc "name" op))
                      (cdr (assoc "color" op))
                      (cdr (assoc "linetype" op))))
    ((= kind "draw_line")
     (ai:draw-line (cdr (assoc "start" op)) (cdr (assoc "end" op)) (cdr (assoc "layer" op))))
    ((= kind "draw_polyline")
     (ai:draw-polyline (cdr (assoc "points" op))
                       (cdr (assoc "layer" op))
                       (cdr (assoc "closed" op))
                       (cdr (assoc "bulges" op))))
    ((= kind "draw_rectangle")
     (ai:draw-rectangle (cdr (assoc "points" op)) (cdr (assoc "layer" op))))
    ((= kind "add_leader")
     (ai:add-leader (cdr (assoc "points" op)) (cdr (assoc "layer" op))))
    ((= kind "draw_circle")
     (ai:draw-circle (cdr (assoc "center" op))
                     (cdr (assoc "radius" op))
                     (cdr (assoc "layer" op))))
    ((= kind "draw_arc")
     (ai:draw-arc (cdr (assoc "center" op))
                  (cdr (assoc "radius" op))
                  (cdr (assoc "start_angle" op))
                  (cdr (assoc "end_angle" op))
                  (cdr (assoc "layer" op))))
    ((= kind "add_text")
     (ai:add-text (cdr (assoc "position" op))
                  (cdr (assoc "text" op))
                  (cdr (assoc "height" op))
                  (cdr (assoc "rotation" op))
                  (cdr (assoc "justify" op))
                  (cdr (assoc "width_factor" op))
                  (cdr (assoc "layer" op))))
    ((= kind "add_dimension")
     (ai:add-dimension (cdr (assoc "kind" op))
                       (cdr (assoc "start" op))
                       (cdr (assoc "end" op))
                       (cdr (assoc "dim_line" op))
                       (cdr (assoc "text_height" op))
                       (cdr (assoc "layer" op))))
    (t (ai:err (strcat "unsupported operation " (if kind kind "<nil>"))))))

(defun ai:result-json (opid kind status echoes ms err / out first)
  (setq out "[" first T)
  (foreach e echoes
    (if (not first) (setq out (strcat out ",")))
    (setq out (strcat out e) first nil))
  (setq out (strcat out "]"))
  (strcat "{\"operation_id\":" (ai:q opid)
          ",\"kind\":" (ai:q kind)
          ",\"status\":" (ai:q status)
          ",\"entities\":" out
          ",\"execution_time_ms\":" (itoa ms)
          ",\"error\":" (if err (ai:q err) "null")
          "}"))

(defun ai:layer-counts-json (layers / out first)
  (setq out "{" first T)
  (foreach l layers
    (if (not first) (setq out (strcat out ",")))
    (setq out (strcat out (ai:q l) ":" (itoa (ai:count-on-layer l))) first nil))
  (strcat out "}"))

(defun ai:run-file
       (reqpath resppath /
        *error* fin fout tmp hdr jobid line op opid kind lay t0 res
        echoes err status n-ok n-err first layers)

  (defun *error* (msg)
    (if fin (close fin))
    (if fout
      (progn
        (write-line "],\"status\":\"error\",\"operations_succeeded\":0," fout)
        (write-line "\"operations_failed\":0,\"verification\":{}," fout)
        (write-line (strcat "\"error\":{\"code\":\"AUTOLISP_RUNNER_ABORTED\",\"message\":"
                            (ai:q (if msg msg "unknown")) "}}") fout)
        (close fout)
        (vl-file-delete resppath)
        (vl-file-rename tmp resppath)))
    (ai:restore-state)
    (princ (strcat "\nAI-CAD: aborted -- " (if msg msg "unknown")))
    (princ))

  (setq fin (open reqpath "r"))
  (if (null fin)
    (progn (princ (strcat "\nAI-CAD: cannot open request file " reqpath)) (princ))
    (progn
      (setq tmp (strcat resppath ".tmp"))
      (setq fout (open tmp "w"))
      (if (null fout)
        (progn (close fin)
               (princ (strcat "\nAI-CAD: cannot write response file " tmp))
               (princ))
        (progn
          (ai:save-state)

          (setq hdr   (read (read-line fin))
                jobid (cdr (assoc "job_id" hdr))
                n-ok 0 n-err 0 first T layers '())

          (write-line (strcat "{\"schema_version\":\"2.0\",\"job_id\":" (ai:q jobid)
                              ",\"library_version\":" (ai:q *AI-CAD-VERSION*)
                              ",\"results\":[") fout)

          (while (setq line (read-line fin))
            (if (/= (vl-string-trim " \t\r" line) "")
              (progn
                (setq op   (read line)
                      opid (cdr (assoc "id" op))
                      kind (cdr (assoc "op" op))
                      lay  (if (= kind "create_layer")
                             (cdr (assoc "name" op))
                             (cdr (assoc "layer" op))))
                (if (and lay (not (member lay layers)))
                  (setq layers (cons lay layers)))

                (setq t0  (ai:ms)
                      res (vl-catch-all-apply 'ai:dispatch (list op)))
                (cond
                  ((vl-catch-all-error-p res)
                   (setq err (strcat "LISP error: " (vl-catch-all-error-message res))
                         echoes '() status "error"))
                  ((= (type res) 'STR)
                   (setq err res echoes '() status "error"))
                  (t (setq err nil echoes res status "success")))
                (if (= status "success") (setq n-ok (1+ n-ok)) (setq n-err (1+ n-err)))

                (if (not first) (write-line "," fout))
                (write-line (ai:result-json opid kind status echoes (- (ai:ms) t0) err) fout)
                (setq first nil))))
          (close fin)
          (setq fin nil)

          (vl-cmdf "_.ZOOM" "_E")

          (write-line "]," fout)
          (write-line (strcat "\"status\":"
                              (ai:q (cond ((= n-err 0) "success")
                                          ((> n-ok 0) "partial")
                                          (t "error"))) ",") fout)
          (write-line (strcat "\"operations_succeeded\":" (itoa n-ok)
                              ",\"operations_failed\":" (itoa n-err) ",") fout)
          (write-line (strcat "\"verification\":{\"entity_count\":" (itoa (ai:count-all))
                              ",\"layers\":" (ai:layer-counts-json (reverse layers))
                              "},") fout)
          (write-line "\"error\":null}" fout)
          (close fout)
          (setq fout nil)
          (vl-file-delete resppath)
          (vl-file-rename tmp resppath)
          (ai:restore-state)
          (princ (strcat "\nAI-CAD: job " (if jobid jobid "?") " finished -- "
                         (itoa n-ok) " ok, " (itoa n-err) " failed."))
          (princ)))))
  (princ))

;;; Manual entry point, for running a request by hand inside AutoCAD.
(defun C:AICADRUN (/ req)
  (setq req (getfiled "AI CAD request file" "" "lsp" 4))
  (if req (ai:run-file req (strcat req ".response.json")))
  (princ))

(princ)
