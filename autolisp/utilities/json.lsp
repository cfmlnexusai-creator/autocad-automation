;;; ------------------------------------------------------------------
;;; AI CAD library -- JSON output helpers.
;;;
;;; Python writes s-expressions for AutoLISP to read natively; AutoLISP
;;; writes JSON for Python to read natively. Each side only ever has to
;;; WRITE the other's format, so neither needs a parser.
;;; ------------------------------------------------------------------

(defun ai:esc (s / i c out)
  (if (null s) (setq s ""))
  (if (/= (type s) 'STR) (setq s (vl-princ-to-string s)))
  (setq out "" i 1)
  (repeat (strlen s)
    (setq c (substr s i 1))
    (setq out
      (cond ((= c "\\") (strcat out "\\\\"))
            ((= c "\"") (strcat out "\\\""))
            ((= c "\n") (strcat out "\\n"))
            ((= c "\t") (strcat out "\\t"))
            (t          (strcat out c))))
    (setq i (1+ i)))
  out)

(defun ai:q (s) (strcat "\"" (ai:esc s) "\""))

(defun ai:num (v)
  (cond ((null v) "null")
        ((= (type v) 'INT) (itoa v))
        ((= (type v) 'REAL) (rtos v 2 6))
        (t "null")))

;; [x,y] from a point.
(defun ai:jpt (p)
  (if (ai:point-p p)
    (strcat "[" (ai:num (float (car p))) "," (ai:num (float (cadr p))) "]")
    "null"))

;; [[x,y],[x,y],...] from a list of points.
(defun ai:jpts (pts / out first)
  (setq out "[" first T)
  (foreach p pts
    (if (not first) (setq out (strcat out ",")))
    (setq out (strcat out (ai:jpt p)) first nil))
  (strcat out "]"))

(defun ai:jstrs (lst / out first)
  (setq out "[" first T)
  (foreach s lst
    (if (not first) (setq out (strcat out ",")))
    (setq out (strcat out (ai:q s)) first nil))
  (strcat out "]"))

;; One entity echo: what AutoCAD actually created, read back from the entity.
(defun ai:echo (handle etype layer geomjson)
  (strcat "{\"handle\":" (ai:q handle)
          ",\"entity_type\":" (ai:q etype)
          ",\"layer\":" (ai:q layer)
          ",\"geometry\":" (if geomjson geomjson "{}") "}"))

(defun ai:ms () (ai:safe-millisecs))

(defun ai:safe-millisecs (/ v)
  (setq v (vl-catch-all-apply 'getvar (list "MILLISECS")))
  (if (and v (= (type v) 'INT)) v 0))
