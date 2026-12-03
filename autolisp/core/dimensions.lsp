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

;;; ------------------------------------------------------------------
;;; Radial, diametric, angular and ordinate dimensions.
;;;
;;; entmake cannot build these reliably (the radial and diametric forms are
;;; rejected outright), so they are created through the ActiveX model-space
;;; methods, which take explicit points and need no entity selection. The
;;; measured value is read back from the created object, so verification
;;; compares what AutoCAD measured rather than what was requested.
;;; ------------------------------------------------------------------

(defun ai:modelspace ()
  (vla-get-ModelSpace (vla-get-ActiveDocument (vlax-get-acad-object))))

;; Run fn with the dimension text height temporarily set, then restore.
(defun ai:with-dimtxt (height fn / old-txt old-asz result)
  (setq old-txt (getvar "DIMTXT") old-asz (getvar "DIMASZ"))
  (if (ai:positive-p height)
    (progn (setvar "DIMTXT" (float height))
           (setvar "DIMASZ" (* (float height) 0.6))))
  (setq result (vl-catch-all-apply fn nil))
  (setvar "DIMTXT" old-txt)
  (setvar "DIMASZ" old-asz)
  result)

(defun ai:dim-echo (obj etype extra)
  (list (ai:echo (vla-get-Handle obj) etype (vla-get-Layer obj)
                 (strcat "{\"measurement\":" (ai:num (vla-get-Measurement obj))
                         ",\"text_override\":" (ai:q (vla-get-TextOverride obj))
                         (if extra (strcat "," extra) "") "}"))))

;; kind is "radius" or "diameter". chord is the point on the circle the leader
;; touches, and far-chord the diametrically opposite point; Python computes both
;; exactly from the centre, radius and angle.
;;
;; The two methods take different points, which is not interchangeable: radial
;; measures from the centre to the chord point, diametric measures between two
;; opposite chord points. Passing the centre to the diametric form produces a
;; dimension that measures the radius and labels it as a diameter.
(defun ai:add-radial-dimension (kind center chord far leader height lay / bad obj)
  (cond
    ((setq bad (ai:check-layer lay)) bad)
    ((not (and (ai:point-p center) (ai:point-p chord)))
     (ai:err "add_radial_dimension needs a centre and a chord point"))
    ((not (member kind '("radius" "diameter")))
     (ai:err "add_radial_dimension kind must be radius or diameter"))
    ((and (= kind "diameter") (not (ai:point-p far)))
     (ai:err "a diameter dimension needs both opposite chord points"))
    (t
     (setq obj (ai:with-dimtxt height
       (function (lambda ()
         (if (= kind "radius")
           (vla-AddDimRadial (ai:modelspace) (vlax-3d-point (ai:p3 center))
                             (vlax-3d-point (ai:p3 chord)) (float (if leader leader 0.0)))
           (vla-AddDimDiametric (ai:modelspace) (vlax-3d-point (ai:p3 chord))
                                (vlax-3d-point (ai:p3 far))
                                (float (if leader leader 0.0))))))))
     (if (vl-catch-all-error-p obj)
       (ai:err (strcat "radial dimension failed: " (vl-catch-all-error-message obj)))
       (progn
         (vla-put-Layer obj lay)
         (ai:dim-echo obj "DIMENSION" (strcat "\"kind\":" (ai:q kind))))))))

;; Three-point angular dimension. The measured angle is echoed in degrees;
;; ActiveX reports radians.
(defun ai:add-angular-dimension (vertex p1 p2 textpt height lay / bad obj)
  (cond
    ((setq bad (ai:check-layer lay)) bad)
    ((not (and (ai:point-p vertex) (ai:point-p p1) (ai:point-p p2) (ai:point-p textpt)))
     (ai:err "add_angular_dimension needs a vertex, two points and a text point"))
    (t
     (setq obj (ai:with-dimtxt height
       (function (lambda ()
         (vla-AddDim3PointAngular (ai:modelspace)
           (vlax-3d-point (ai:p3 vertex)) (vlax-3d-point (ai:p3 p1))
           (vlax-3d-point (ai:p3 p2)) (vlax-3d-point (ai:p3 textpt)))))))
     (if (vl-catch-all-error-p obj)
       (ai:err (strcat "angular dimension failed: " (vl-catch-all-error-message obj)))
       (progn
         (vla-put-Layer obj lay)
         (list (ai:echo (vla-get-Handle obj) "DIMENSION" (vla-get-Layer obj)
                 (strcat "{\"measurement\":" (ai:num (ai:rad->deg (vla-get-Measurement obj)))
                         ",\"kind\":\"angular\"}"))))))))

;; Ordinate dimension. axis "x" measures the X ordinate of the feature point,
;; "y" the Y ordinate, both relative to the current UCS origin.
(defun ai:add-ordinate-dimension (axis feature leader height lay / bad obj)
  (cond
    ((setq bad (ai:check-layer lay)) bad)
    ((not (and (ai:point-p feature) (ai:point-p leader)))
     (ai:err "add_ordinate_dimension needs a feature point and a leader endpoint"))
    ((not (member axis '("x" "y"))) (ai:err "add_ordinate_dimension axis must be x or y"))
    (t
     (setq obj (ai:with-dimtxt height
       (function (lambda ()
         (vla-AddDimOrdinate (ai:modelspace) (vlax-3d-point (ai:p3 feature))
                             (vlax-3d-point (ai:p3 leader))
                             (if (= axis "x") :vlax-true :vlax-false))))))
     (if (vl-catch-all-error-p obj)
       (ai:err (strcat "ordinate dimension failed: " (vl-catch-all-error-message obj)))
       (progn
         (vla-put-Layer obj lay)
         (ai:dim-echo obj "DIMENSION" (strcat "\"kind\":" (ai:q (strcat "ordinate_" axis)))))))))
