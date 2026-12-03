;;; ------------------------------------------------------------------
;;; AI CAD library -- boundary hatching and solid fills.
;;;
;;; A hatch cannot be entmade reliably, so the ActiveX route is used: a
;;; temporary closed boundary polyline is created, appended as the outer loop
;;; (and any further loops as islands), then deleted. The hatch is created
;;; non-associative, so deleting the boundary leaves the fill geometry intact
;;; and the drawing holds exactly one entity per operation.
;;;
;;; The echo reports the area AutoCAD computed for the filled region. That is
;;; the check that matters: a boundary that failed to close, or an island that
;;; was not subtracted, changes the area and cannot pass silently.
;;; ------------------------------------------------------------------

(defun ai:hatch-boundary (pts lay / data)
  "Create a temporary closed LWPOLYLINE and return its VLA object."
  (setq data (list (cons 0 "LWPOLYLINE")
                   (cons 100 "AcDbEntity")
                   (cons 8 lay)
                   (cons 100 "AcDbPolyline")
                   (cons 90 (length pts))
                   (cons 70 1)))
  (foreach p pts (setq data (append data (list (cons 10 (ai:p2 p))))))
  (if (entmake data) (vlax-ename->vla-object (entlast)) nil))

(defun ai:append-loop (hat obj outer / arr)
  (setq arr (vlax-make-safearray vlax-vbObject '(0 . 0)))
  (vlax-safearray-fill arr (list obj))
  (if outer
    (vla-AppendOuterLoop hat (vlax-make-variant arr))
    (vla-AppendInnerLoop hat (vlax-make-variant arr))))

;; pattern "SOLID" gives a solid fill; any other name is a predefined pattern.
;; islands is a list of point lists, each a closed boundary to subtract.
(defun ai:add-hatch (pts islands pattern scale angle lay
                     / bad hat outer inner made result lo hi)
  (cond
    ((setq bad (ai:check-layer lay)) bad)
    ((< (length pts) 3) (ai:err "add_hatch needs at least 3 boundary points"))
    ((or (null pattern) (= pattern "")) (ai:err "add_hatch needs a pattern name"))
    ((not (ai:positive-p scale)) (ai:err "add_hatch needs a positive pattern scale"))
    (t
     (setq made '())
     (setq result (vl-catch-all-apply
       (function (lambda ()
         (setq outer (ai:hatch-boundary pts lay))
         (if (null outer) (vl-exit-with-error "boundary polyline could not be created"))
         (setq made (list outer))
         (setq hat (vla-AddHatch (ai:modelspace) 1 pattern :vlax-false 0))
         (ai:append-loop hat outer T)
         (foreach island islands
           (setq inner (ai:hatch-boundary island lay))
           (if inner
             (progn (setq made (cons inner made))
                    (ai:append-loop hat inner nil))))
         (if (/= (strcase pattern) "SOLID")
           (progn (vla-put-PatternScale hat (float scale))
                  (vla-put-PatternAngle hat (ai:deg->rad (if angle angle 0.0)))))
         (vla-put-Layer hat lay)
         (vla-Evaluate hat)
         T))))
     ;; The temporary boundaries go whether or not the hatch succeeded, so a
     ;; failed operation never leaves stray geometry behind for the next one.
     (foreach obj made (vl-catch-all-apply 'vla-Delete (list obj)))
     (cond
       ((vl-catch-all-error-p result)
        (ai:err (strcat "hatch failed: " (vl-catch-all-error-message result))))
       ((null hat) (ai:err "hatch boundary could not be created"))
       (t
        (vla-getboundingbox hat 'lo 'hi)
        (list (ai:echo (vla-get-Handle hat) "HATCH" (vla-get-Layer hat)
                (strcat "{\"pattern\":" (ai:q (vla-get-PatternName hat))
                        ",\"area\":" (ai:num (vla-get-Area hat))
                        ",\"loops\":" (ai:num (vla-get-NumberOfLoops hat))
                        ",\"scale\":" (ai:num (vla-get-PatternScale hat))
                        ",\"angle\":" (ai:num (ai:rad->deg (vla-get-PatternAngle hat)))
                        ",\"bounds_min\":" (ai:jpt (vlax-safearray->list lo))
                        ",\"bounds_max\":" (ai:jpt (vlax-safearray->list hi))
                        "}"))))))))
