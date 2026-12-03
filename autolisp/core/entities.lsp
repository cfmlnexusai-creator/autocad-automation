;;; ------------------------------------------------------------------
;;; AI CAD library -- geometric entities.
;;;
;;; Every function creates the entity with entmake (no interactive command
;;; sequences) and then reads the created entity back with entget, so the
;;; echo reports what AutoCAD actually stored rather than what was asked
;;; for. Verification compares those values against the approved plan.
;;; ------------------------------------------------------------------

(defun ai:draw-line (p1 p2 lay / bad ed e)
  (cond
    ((setq bad (ai:check-layer lay)) bad)
    ((not (and (ai:point-p p1) (ai:point-p p2))) (ai:err "draw_line needs two points"))
    ((not (entmake (list (cons 0 "LINE")
                         (cons 8 lay)
                         (cons 10 (ai:p3 p1))
                         (cons 11 (ai:p3 p2)))))
     (ai:err "entmake LINE failed"))
    (t
     (setq e (entlast) ed (entget e))
     (list (ai:echo (cdr (assoc 5 ed)) "LINE" (cdr (assoc 8 ed))
                    (strcat "{\"start\":" (ai:jpt (cdr (assoc 10 ed)))
                            ",\"end\":" (ai:jpt (cdr (assoc 11 ed))) "}"))))))

(defun ai:draw-polyline (pts lay closed bulges / bad data e ed i p obj payload)
  (cond
    ((setq bad (ai:check-layer lay)) bad)
    ((< (length pts) 2) (ai:err "draw_polyline needs at least 2 points"))
    ((and bulges (/= (length bulges) (- (length pts) (if closed 0 1))))
     (ai:err "draw_polyline requires one bulge per segment"))
    (t
     (setq data (list (cons 0 "LWPOLYLINE")
                      (cons 100 "AcDbEntity")
                      (cons 8 lay)
                      (cons 100 "AcDbPolyline")
                      (cons 90 (length pts))
                      (cons 70 (if closed 1 0))))
     (setq i 0)
     (foreach p pts
       (setq data (append data (list (cons 10 (ai:p2 p)))))
       (if (and bulges (< i (length bulges)))
         (setq data (append data (list (cons 42 (float (nth i bulges)))))))
       (setq i (1+ i)))
     (if (not (entmake data))
       (ai:err "entmake LWPOLYLINE failed")
       (progn
         (setq e (entlast) ed (entget e))
         (setq payload "")
         (if bulges
           (progn
             (setq obj (vlax-ename->vla-object e) i 0 payload ",\"bulges\":[")
             (repeat (length bulges)
               (setq payload (strcat payload (if (= i 0) "" ",")
                                     (rtos (vla-GetBulge obj i) 2 9))
                     i (1+ i)))
             (setq payload (strcat payload "]"))))
         (list (ai:echo (cdr (assoc 5 ed)) "LWPOLYLINE" (cdr (assoc 8 ed))
                        (strcat "{\"points\":" (ai:jpts (ai:all-10 ed))
                                ",\"closed\":"
                                (if (= 1 (logand 1 (cdr (assoc 70 ed)))) "true" "false")
                                payload "}"))))))))

;; A rectangle is a closed polyline; the caller supplies the four corners.
(defun ai:draw-rectangle (pts lay)
  (if (/= (length pts) 4)
    (ai:err "draw_rectangle needs exactly 4 corners")
    (ai:draw-polyline pts lay T nil)))

(defun ai:draw-circle (center radius lay / bad e ed)
  (cond
    ((setq bad (ai:check-layer lay)) bad)
    ((not (ai:point-p center)) (ai:err "draw_circle needs a centre point"))
    ((not (ai:positive-p radius)) (ai:err "draw_circle needs a positive radius"))
    ((not (entmake (list (cons 0 "CIRCLE")
                         (cons 8 lay)
                         (cons 10 (ai:p3 center))
                         (cons 40 (float radius)))))
     (ai:err "entmake CIRCLE failed"))
    (t
     (setq e (entlast) ed (entget e))
     (list (ai:echo (cdr (assoc 5 ed)) "CIRCLE" (cdr (assoc 8 ed))
                    (strcat "{\"center\":" (ai:jpt (cdr (assoc 10 ed)))
                            ",\"radius\":" (ai:num (cdr (assoc 40 ed))) "}"))))))

;; Angles arrive in degrees and are echoed back in degrees; DXF stores radians.
(defun ai:draw-arc (center radius start-deg end-deg lay / bad e ed)
  (cond
    ((setq bad (ai:check-layer lay)) bad)
    ((not (ai:point-p center)) (ai:err "draw_arc needs a centre point"))
    ((not (ai:positive-p radius)) (ai:err "draw_arc needs a positive radius"))
    ((not (entmake (list (cons 0 "ARC")
                         (cons 8 lay)
                         (cons 10 (ai:p3 center))
                         (cons 40 (float radius))
                         (cons 50 (ai:deg->rad start-deg))
                         (cons 51 (ai:deg->rad end-deg)))))
     (ai:err "entmake ARC failed"))
    (t
     (setq e (entlast) ed (entget e))
     (list (ai:echo (cdr (assoc 5 ed)) "ARC" (cdr (assoc 8 ed))
                    (strcat "{\"center\":" (ai:jpt (cdr (assoc 10 ed)))
                            ",\"radius\":" (ai:num (cdr (assoc 40 ed)))
                            ",\"start_angle\":" (ai:num (ai:rad->deg (cdr (assoc 50 ed))))
                            ",\"end_angle\":" (ai:num (ai:rad->deg (cdr (assoc 51 ed))))
                            "}"))))))

;; An ellipse or elliptical arc. The caller supplies the centre, the major-axis
;; vector relative to that centre, the minor/major ratio and the start and end
;; parameters in degrees (0 and 360 for a full ellipse). Parameters are echoed
;; back in degrees; DXF stores radians.
(defun ai:draw-ellipse (center major ratio start-deg end-deg lay / bad e ed)
  (cond
    ((setq bad (ai:check-layer lay)) bad)
    ((not (ai:point-p center)) (ai:err "draw_ellipse needs a centre point"))
    ((not (ai:point-p major)) (ai:err "draw_ellipse needs a major axis vector"))
    ((zerop (distance '(0.0 0.0) (ai:p2 major)))
     (ai:err "draw_ellipse needs a non-zero major axis"))
    ((not (and (numberp ratio) (> ratio 0.0) (<= ratio 1.0)))
     (ai:err "draw_ellipse needs a minor/major ratio in (0,1]"))
    ((not (entmake (list (cons 0 "ELLIPSE")
                         (cons 100 "AcDbEntity")
                         (cons 8 lay)
                         (cons 100 "AcDbEllipse")
                         (cons 10 (ai:p3 center))
                         (cons 11 (ai:p3 major))
                         (cons 210 (list 0.0 0.0 1.0))
                         (cons 40 (float ratio))
                         (cons 41 (ai:deg->rad start-deg))
                         (cons 42 (ai:deg->rad end-deg)))))
     (ai:err "entmake ELLIPSE failed"))
    (t
     (setq e (entlast) ed (entget e))
     (list (ai:echo (cdr (assoc 5 ed)) "ELLIPSE" (cdr (assoc 8 ed))
                    (strcat "{\"center\":" (ai:jpt (cdr (assoc 10 ed)))
                            ",\"major_axis\":" (ai:jpt (cdr (assoc 11 ed)))
                            ",\"ratio\":" (ai:num (cdr (assoc 40 ed)))
                            ",\"start_param\":" (ai:num (ai:rad->deg (cdr (assoc 41 ed))))
                            ",\"end_param\":" (ai:num (ai:rad->deg (cdr (assoc 42 ed))))
                            "}"))))))
