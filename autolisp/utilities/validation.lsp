;;; ------------------------------------------------------------------
;;; AI CAD library -- defensive checks.
;;;
;;; Operation functions return a LIST of entity echoes on success, or a
;;; STRING beginning with "ERR:" on failure. No exceptions are raised, so
;;; one bad operation never aborts a batch.
;;; ------------------------------------------------------------------

(defun ai:err (msg) (strcat "ERR: " msg))

(defun ai:point-p (p)
  (and p (listp p) (>= (length p) 2)
       (numberp (car p)) (numberp (cadr p))))

(defun ai:positive-p (v) (and (numberp v) (> v 0.0)))

(defun ai:layer-ok-p (lay)
  (and lay (= (type lay) 'STR) (> (strlen lay) 0) (tblsearch "LAYER" lay)))

;; Returns nil when everything is fine, or an "ERR: ..." string.
(defun ai:check-layer (lay)
  (cond ((null lay) (ai:err "operation requires a layer"))
        ((not (tblsearch "LAYER" lay))
         (ai:err (strcat "layer does not exist: " lay)))
        (t nil)))
