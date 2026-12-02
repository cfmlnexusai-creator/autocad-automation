;;; ------------------------------------------------------------------
;;; AI CAD library -- system variable save/restore.
;;;
;;; Drawing operations must leave the user's AutoCAD exactly as they found
;;; it, including when a job aborts part way through.
;;; ------------------------------------------------------------------

(setq *AI-SAVED-VARS* nil)

(defun ai:save-state ()
  (setq *AI-SAVED-VARS*
    (list (cons "CMDECHO" (getvar "CMDECHO"))
          (cons "OSMODE"  (getvar "OSMODE"))
          (cons "CLAYER"  (getvar "CLAYER"))
          (cons "DIMTXT"  (getvar "DIMTXT"))
          (cons "DIMASZ"  (getvar "DIMASZ"))
          (cons "ATTDIA"  (getvar "ATTDIA"))))
  (setvar "CMDECHO" 0)
  (setvar "OSMODE" 0)
  (setvar "ATTDIA" 0)
  *AI-SAVED-VARS*)

(defun ai:restore-state ()
  (if *AI-SAVED-VARS*
    (foreach pair *AI-SAVED-VARS*
      (vl-catch-all-apply 'setvar (list (car pair) (cdr pair)))))
  (setq *AI-SAVED-VARS* nil)
  (princ))
