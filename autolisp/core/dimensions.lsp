;;; ------------------------------------------------------------------
;;; AI CAD library -- linear and aligned dimensions.
;;;
;;; DIMENSION entities are impractical to entmake reliably, so this is the
;;; one place a native command is used. The current layer and dimension
;;; variables are set and restored around the call.
;;; ------------------------------------------------------------------

(defun ai:add-dimension (kind p1 p2 dimpt height lay / bad old-layer old-txt old-asz e ed cmd)
  (cond
    ((setq bad (ai:check-layer lay)) bad)
    ((not (and (ai:point-p p1) (ai:point-p p2) (ai:point-p dimpt)))
     (ai:err "add_dimension needs start, end and dim_line points"))
    (t
     (setq old-layer (getvar "CLAYER")
           old-txt   (getvar "DIMTXT")
           old-asz   (getvar "DIMASZ"))
     (setvar "CLAYER" lay)
     (if (ai:positive-p height)
       (progn (setvar "DIMTXT" (float height))
              (setvar "DIMASZ" (* (float height) 0.6))))

     (setq cmd (if (= kind "aligned") "_.DIMALIGNED" "_.DIMLINEAR"))
     (cond
       ((= kind "linear_horizontal")
        (vl-cmdf cmd (ai:p3 p1) (ai:p3 p2) "_Horizontal" (ai:p3 dimpt)))
       ((= kind "linear_vertical")
        (vl-cmdf cmd (ai:p3 p1) (ai:p3 p2) "_Vertical" (ai:p3 dimpt)))
       (t
        (vl-cmdf cmd (ai:p3 p1) (ai:p3 p2) (ai:p3 dimpt))))

     (setvar "CLAYER" old-layer)
     (setvar "DIMTXT" old-txt)
     (setvar "DIMASZ" old-asz)

     (setq e (entlast) ed (if e (entget e) nil))
     ;; Group 42 (the measured value) is only populated once the dimension is
     ;; regenerated, so it reads 0 immediately after creation and is useless
     ;; for verification. Groups 13 and 14 are the extension line origins and
     ;; ARE set at creation: echoing those lets Python check the dimension
     ;; against the two points it asked to be measured.
     (if (and ed (= (cdr (assoc 0 ed)) "DIMENSION"))
       (list (ai:echo (cdr (assoc 5 ed)) "DIMENSION" (cdr (assoc 8 ed))
                      (strcat "{\"measurement\":" (ai:num (cdr (assoc 42 ed)))
                              ",\"extension_1\":" (ai:jpt (cdr (assoc 13 ed)))
                              ",\"extension_2\":" (ai:jpt (cdr (assoc 14 ed)))
                              ",\"definition_point\":" (ai:jpt (cdr (assoc 10 ed)))
                              ",\"kind\":" (ai:q kind) "}")))
       (ai:err "dimension command did not create a DIMENSION entity")))))
