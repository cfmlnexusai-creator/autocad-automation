;;; ------------------------------------------------------------------
;;; AI CAD library -- text annotation.
;;; ------------------------------------------------------------------

;; DXF group 72 horizontal justification: 0 left, 1 centre, 2 right.
(defun ai:justify-code (j)
  (cond ((= j "left") 0)
        ((= j "right") 2)
        (t 1)))

(defun ai:add-text (pt txt height rotation justify width-factor lay / bad e ed code lo hi)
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
                         (cons 41 (float (if width-factor width-factor 1.0)))
                         (cons 1 txt)
                         (cons 50 (ai:deg->rad (if rotation rotation 0.0)))
                         (cons 72 code)
                         (cons 73 2)
                         (cons 11 (ai:p3 pt)))))
     (ai:err "entmake TEXT failed"))
    (t
     (setq e (entlast) ed (entget e))
     (vla-getboundingbox (vlax-ename->vla-object e) 'lo 'hi)
     (list (ai:echo (cdr (assoc 5 ed)) "TEXT" (cdr (assoc 8 ed))
                    (strcat "{\"position\":" (ai:jpt (cdr (assoc 11 ed)))
                            ",\"text\":" (ai:q (cdr (assoc 1 ed)))
                            ",\"height\":" (ai:num (cdr (assoc 40 ed)))
                            ",\"horizontal_justification\":" (ai:num (if (assoc 72 ed) (cdr (assoc 72 ed)) 0))
                            ",\"vertical_justification\":" (ai:num (cdr (assoc 73 ed)))
                            ",\"width_factor\":" (ai:num (cdr (assoc 41 ed)))
                            ",\"bounds_min\":" (ai:jpt (vlax-safearray->list lo))
                            ",\"bounds_max\":" (ai:jpt (vlax-safearray->list hi))
                            ",\"rotation\":" (ai:num (ai:rad->deg (cdr (assoc 50 ed))))
                            "}"))))))
(defun ai:add-leader (pts lay / bad data e ed)
  (cond
    ((setq bad (ai:check-layer lay)) bad)
    ((< (length pts) 2) (ai:err "add_leader needs at least two points"))
    (t
     (setq data (append
       (list '(0 . "LEADER") '(100 . "AcDbEntity") (cons 8 lay)
             '(100 . "AcDbLeader") (cons 3 (getvar "DIMSTYLE"))
             '(71 . 1) '(72 . 0) '(73 . 3) '(74 . 0) '(75 . 0)
             (cons 76 (length pts)))
       (mapcar '(lambda (pt) (cons 10 (ai:p3 pt))) pts)
       (list '(210 0.0 0.0 1.0) '(211 1.0 0.0 0.0))))
     (if (not (entmake data))
       (ai:err "entmake LEADER failed")
       (progn
         (setq e (entlast) ed (entget e))
         (list (ai:echo (cdr (assoc 5 ed)) "LEADER" (cdr (assoc 8 ed))
                        (strcat "{\"points\":" (ai:jpts (ai:all-10 ed)) "}"))))))))

;; DXF group 71 attachment: 1 top-left ... 9 bottom-right.
(defun ai:attach-code (a)
  (cond ((= a "top_left") 1) ((= a "top_center") 2) ((= a "top_right") 3)
        ((= a "middle_left") 4) ((= a "middle_center") 5) ((= a "middle_right") 6)
        ((= a "bottom_left") 7) ((= a "bottom_center") 8) ((= a "bottom_right") 9)
        (t 1)))

;; Multi-line text. AutoCAD splits a long string across group 3 chunks with the
;; remainder in group 1, so the echo reassembles them in order: comparing only
;; group 1 would silently pass a truncated note.
(defun ai:mtext-string (ed / out)
  (setq out "")
  (foreach pair ed
    (if (= (car pair) 3) (setq out (strcat out (cdr pair)))))
  (strcat out (cdr (assoc 1 ed))))

(defun ai:add-mtext (pt txt height width attach rotation lay / bad e ed code lo hi)
  (setq code (ai:attach-code (if attach attach "top_left")))
  (cond
    ((setq bad (ai:check-layer lay)) bad)
    ((not (ai:point-p pt)) (ai:err "add_mtext needs an insertion point"))
    ((not (ai:positive-p height)) (ai:err "add_mtext needs a positive height"))
    ((not (and (numberp width) (>= width 0.0))) (ai:err "add_mtext needs a non-negative width"))
    ((or (null txt) (= txt "")) (ai:err "add_mtext needs non-empty text"))
    ((not (entmake (list (cons 0 "MTEXT")
                         (cons 100 "AcDbEntity")
                         (cons 8 lay)
                         (cons 100 "AcDbMText")
                         (cons 10 (ai:p3 pt))
                         (cons 40 (float height))
                         (cons 41 (float width))
                         (cons 71 code)
                         (cons 72 5)
                         (cons 1 txt)
                         (cons 50 (ai:deg->rad (if rotation rotation 0.0)))
                         (cons 7 "Standard"))))
     (ai:err "entmake MTEXT failed"))
    (t
     (setq e (entlast) ed (entget e))
     (vla-getboundingbox (vlax-ename->vla-object e) 'lo 'hi)
     (list (ai:echo (cdr (assoc 5 ed)) "MTEXT" (cdr (assoc 8 ed))
                    (strcat "{\"position\":" (ai:jpt (cdr (assoc 10 ed)))
                            ",\"text\":" (ai:q (ai:mtext-string ed))
                            ",\"height\":" (ai:num (cdr (assoc 40 ed)))
                            ",\"width\":" (ai:num (cdr (assoc 41 ed)))
                            ",\"attachment\":" (ai:num (cdr (assoc 71 ed)))
                            ",\"rotation\":" (ai:num (ai:rad->deg (cdr (assoc 50 ed))))
                            ",\"bounds_min\":" (ai:jpt (vlax-safearray->list lo))
                            ",\"bounds_max\":" (ai:jpt (vlax-safearray->list hi))
                            "}"))))))
