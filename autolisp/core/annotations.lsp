;;; ------------------------------------------------------------------
;;; AI CAD library -- text annotation.
;;; ------------------------------------------------------------------

;; DXF group 72 horizontal justification: 0 left, 1 centre, 2 right.
(defun ai:justify-code (j)
  (cond ((= j "left") 0)
        ((= j "right") 2)
        (t 1)))

(defun ai:add-text (pt txt height rotation justify lay / bad e ed code)
  (setq code (ai:justify-code (if justify justify "center")))
  (cond
    ((setq bad (ai:check-layer lay)) bad)
    ((not (ai:point-p pt)) (ai:err "add_text needs a position"))
    ((not (ai:positive-p height)) (ai:err "add_text needs a positive height"))
    ((or (null txt) (= txt "")) (ai:err "add_text needs non-empty text"))
    ((not (entmake (list (cons 0 "TEXT")
                         (cons 8 lay)
                         (cons 10 (ai:p3 pt))
                         (cons 40 (float height))
                         (cons 1 txt)
                         (cons 50 (ai:deg->rad (if rotation rotation 0.0)))
                         (cons 72 code)
                         (cons 73 2)
                         (cons 11 (ai:p3 pt)))))
     (ai:err "entmake TEXT failed"))
    (t
     (setq e (entlast) ed (entget e))
     (list (ai:echo (cdr (assoc 5 ed)) "TEXT" (cdr (assoc 8 ed))
                    (strcat "{\"position\":" (ai:jpt (cdr (assoc 11 ed)))
                            ",\"text\":" (ai:q (cdr (assoc 1 ed)))
                            ",\"height\":" (ai:num (cdr (assoc 40 ed)))
                            ",\"rotation\":" (ai:num (ai:rad->deg (cdr (assoc 50 ed))))
                            "}"))))))
