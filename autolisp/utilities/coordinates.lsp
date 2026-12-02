;;; ------------------------------------------------------------------
;;; AI CAD library -- coordinate helpers.
;;; ------------------------------------------------------------------

;; Force a point to 2 ordinates.
(defun ai:p2 (p)
  (if p (list (float (car p)) (float (cadr p))) nil))

;; Force a point to 3 ordinates; AutoCAD entity data expects Z.
(defun ai:p3 (p)
  (cond ((null p) nil)
        ((>= (length p) 3) (list (float (car p)) (float (cadr p)) (float (caddr p))))
        (t (list (float (car p)) (float (cadr p)) 0.0))))

(defun ai:deg->rad (d) (* (/ (float d) 180.0) pi))

(defun ai:rad->deg (r) (/ (* (float r) 180.0) pi))

;; All group-10 points of an entity definition list, in order.
(defun ai:all-10 (ed / out)
  (setq out '())
  (foreach pair ed
    (if (= (car pair) 10) (setq out (cons (cdr pair) out))))
  (reverse out))
