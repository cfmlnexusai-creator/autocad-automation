;;; ------------------------------------------------------------------
;;; AI CAD library -- layers.
;;; ------------------------------------------------------------------

;; A linetype that is not loaded makes the LAYER entmake fail outright, so
;; load it on demand. Linetypes are presentation, not geometry: if the pattern
;; is unavailable the layer is still created, as Continuous.
(defun ai:ensure-linetype (lt / old-filedia)
  (cond
    ((or (null lt) (= lt "") (= (strcase lt) "CONTINUOUS")) "Continuous")
    ((tblsearch "LTYPE" lt) lt)
    (t
     (setq old-filedia (getvar "FILEDIA"))
     (setvar "FILEDIA" 0)
     (vl-catch-all-apply 'vl-cmdf (list "_.-LINETYPE" "_Load" lt "acad.lin" ""))
     (setvar "FILEDIA" old-filedia)
     (if (tblsearch "LTYPE" lt)
       lt
       (progn
         (princ (strcat "\nAI-CAD: linetype " lt " unavailable, using Continuous"))
         "Continuous")))))

(defun ai:create-layer (name color linetype / lt)
  (cond
    ((or (null name) (= name "")) (ai:err "create_layer requires a name"))
    ((tblsearch "LAYER" name) (list))
    (t
     (setq lt (ai:ensure-linetype linetype))
     (if (entmake (list (cons 0 "LAYER")
                        (cons 100 "AcDbSymbolTableRecord")
                        (cons 100 "AcDbLayerTableRecord")
                        (cons 2 name)
                        (cons 70 0)
                        (cons 62 (if color (fix color) 7))
                        (cons 6 lt)))
       (list)
       (ai:err (strcat "could not create layer " name " with linetype " lt))))))

(defun ai:count-on-layer (lay / ss)
  (if (setq ss (ssget "_X" (list (cons 8 lay)))) (sslength ss) 0))

(defun ai:count-all (/ ss)
  (if (setq ss (ssget "_X")) (sslength ss) 0))

(defun ai:list-layers (/ out rec)
  (setq out '() rec (tblnext "LAYER" T))
  (while rec
    (setq out (cons (cdr (assoc 2 rec)) out))
    (setq rec (tblnext "LAYER")))
  (reverse out))
