;;; ------------------------------------------------------------------
;;; AI CAD library -- block definitions, insertion and attributes.
;;;
;;; A definition is built directly inside the block table record through the
;;; ActiveX add methods, so no geometry is ever created in model space and
;;; then moved. Each item arrives as a tagged list from Python:
;;;
;;;   ("line"      (x1 y1) (x2 y2))
;;;   ("circle"    (cx cy) radius)
;;;   ("arc"       (cx cy) radius start-deg end-deg)
;;;   ("polyline"  closed (x1 y1) (x2 y2) ...)
;;;   ("text"      (x y) "string" height rotation-deg)
;;;   ("attribute" (x y) "TAG" "prompt" "default" height)
;;;
;;; Geometry inside a definition is drawn on layer 0 so an insertion takes the
;;; layer it is placed on, which is the drafting convention for symbols.
;;; ------------------------------------------------------------------

(defun ai:blocks ()
  (vla-get-Blocks (vla-get-ActiveDocument (vlax-get-acad-object))))

(defun ai:block-exists (name / probe)
  (setq probe (vl-catch-all-apply 'vla-Item (list (ai:blocks) name)))
  (if (vl-catch-all-error-p probe) nil probe))

(defun ai:block-polyline (bd closed pts / arr flat obj)
  (setq flat '())
  (foreach p pts (setq flat (append flat (list (float (car p)) (float (cadr p))))))
  (setq arr (vlax-make-safearray vlax-vbDouble (cons 0 (1- (length flat)))))
  (vlax-safearray-fill arr flat)
  (setq obj (vla-AddLightWeightPolyline bd arr))
  (if closed (vla-put-Closed obj :vlax-true))
  obj)

(defun ai:block-item (bd item / kind obj)
  (setq kind (car item))
  (cond
    ((= kind "line")
     (vla-AddLine bd (vlax-3d-point (ai:p3 (nth 1 item))) (vlax-3d-point (ai:p3 (nth 2 item)))))
    ((= kind "circle")
     (vla-AddCircle bd (vlax-3d-point (ai:p3 (nth 1 item))) (float (nth 2 item))))
    ((= kind "arc")
     (vla-AddArc bd (vlax-3d-point (ai:p3 (nth 1 item))) (float (nth 2 item))
                 (ai:deg->rad (nth 3 item)) (ai:deg->rad (nth 4 item))))
    ((= kind "polyline")
     (ai:block-polyline bd (nth 1 item) (cddr item)))
    ((= kind "text")
     (setq obj (vla-AddText bd (nth 2 item) (vlax-3d-point (ai:p3 (nth 1 item)))
                            (float (nth 3 item))))
     (vla-put-Rotation obj (ai:deg->rad (nth 4 item)))
     obj)
    ((= kind "attribute")
     (vla-AddAttribute bd (float (nth 5 item)) acAttributeModeNormal
                       (nth 3 item) (vlax-3d-point (ai:p3 (nth 1 item)))
                       (nth 2 item) (nth 4 item)))
    (t (vl-exit-with-error (strcat "unsupported block item " (vl-princ-to-string kind))))))

;; Redefining an existing block would silently change every insertion already
;; in the drawing, so an existing definition is left alone and reported.
(defun ai:define-block (name items / bd result tags created)
  (cond
    ((or (null name) (= name "")) (ai:err "define_block requires a name"))
    ((null items) (ai:err "define_block requires at least one item"))
    ((ai:block-exists name) (list))
    (t
     (setq result (vl-catch-all-apply
       (function (lambda ()
         (setq bd (vla-Add (ai:blocks) (vlax-3d-point '(0.0 0.0 0.0)) name))
         (setq created 0 tags '())
         (foreach item items
           (ai:block-item bd item)
           (setq created (1+ created))
           (if (= (car item) "attribute") (setq tags (cons (nth 3 item) tags))))
         T))))
     (if (vl-catch-all-error-p result)
       (ai:err (strcat "define_block failed: " (vl-catch-all-error-message result)))
       (list)))))

;; attributes is a list of ("TAG" "value") pairs. Every supplied tag must exist
;; on the insertion or the operation fails: a silently ignored tag would leave
;; an unlabelled symbol in the drawing.
(defun ai:insert-block (name pt xscale yscale rotation attributes lay
                        / bad ref result found pairs out insert)
  (cond
    ((setq bad (ai:check-layer lay)) bad)
    ((not (ai:point-p pt)) (ai:err "insert_block needs an insertion point"))
    ((not (ai:block-exists name)) (ai:err (strcat "block is not defined: " (if name name "<nil>"))))
    ((not (and (ai:positive-p xscale) (ai:positive-p yscale)))
     (ai:err "insert_block needs positive scale factors"))
    (t
     (setq result (vl-catch-all-apply
       (function (lambda ()
         (setq ref (vla-InsertBlock (ai:modelspace) (vlax-3d-point (ai:p3 pt)) name
                                    (float xscale) (float yscale) 1.0
                                    (ai:deg->rad (if rotation rotation 0.0))))
         (vla-put-Layer ref lay)
         (setq pairs '())
         (if (= (vla-get-HasAttributes ref) :vlax-true)
           (setq pairs (vlax-safearray->list (vlax-variant-value (vla-GetAttributes ref)))))
         (foreach wanted attributes
           (setq found nil)
           (foreach att pairs
             (if (= (strcase (vla-get-TagString att)) (strcase (car wanted)))
               (progn (vla-put-TextString att (cadr wanted)) (setq found T))))
           (if (not found)
             (vl-exit-with-error (strcat "block " name " has no attribute " (car wanted)))))
         T))))
     (if (vl-catch-all-error-p result)
       (progn (if ref (vl-catch-all-apply 'vla-Delete (list ref)))
              (ai:err (strcat "insert_block failed: " (vl-catch-all-error-message result))))
       (progn
         (setq out "" insert (vlax-safearray->list
                               (vlax-variant-value (vla-get-InsertionPoint ref))))
         (foreach att pairs
           (setq out (strcat out (if (= out "") "" ",")
                             "{\"tag\":" (ai:q (vla-get-TagString att))
                             ",\"value\":" (ai:q (vla-get-TextString att)) "}")))
         (list (ai:echo (vla-get-Handle ref) "INSERT" (vla-get-Layer ref)
                 (strcat "{\"name\":" (ai:q (vla-get-Name ref))
                         ",\"position\":" (ai:jpt insert)
                         ",\"x_scale\":" (ai:num (vla-get-XScaleFactor ref))
                         ",\"y_scale\":" (ai:num (vla-get-YScaleFactor ref))
                         ",\"rotation\":" (ai:num (ai:rad->deg (vla-get-Rotation ref)))
                         ",\"attributes\":[" out "]}"))))))))
