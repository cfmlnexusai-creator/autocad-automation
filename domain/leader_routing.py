"""Bounded leader routing for input views that authorize automatic routing.

Keep the label landing and all reinforcement geometry fixed. Each arrow must
attach to a supplied vertex of its own bar.
"""
from itertools import combinations


def crosses(a, b, c, d):
    def side(p, q, r):
        return (q[0]-p[0])*(r[1]-p[1]) - (q[1]-p[1])*(r[0]-p[0])
    return side(a,b,c)*side(a,b,d) < 0 and side(c,d,a)*side(c,d,b) < 0


def intersections(p, q):
    return sum(crosses(a,b,c,d) for a,b in zip(p,p[1:]) for c,d in zip(q,q[1:]))


def route_leaders(view):
    paths = {g.mark:g.path for g in view.members.groups}
    leaders = view.leaders
    for _ in range(3):
        improved = False
        for i, leader in enumerate(leaders):
            others = [l.vertices for j,l in enumerate(leaders) if i != j]
            def score(route):
                return sum(intersections(route, other) for other in others)
            best = leader.vertices
            cost = score(best)
            if not cost:
                continue
            end = best[-1]
            for start in paths[leader.mark]:
                for fraction in (0.85, 0.65, 0.4, 0.2):
                    elbow = (start[0]+fraction*(end[0]-start[0]), end[1])
                    route = [start, elbow, end]
                    if elbow == start or elbow == end:
                        continue
                    new_cost = score(route)
                    if new_cost < cost:
                        best, cost, improved = route, new_cost, True
            leader.vertices = best
        if not improved:
            break
    # A crossing pair can require both arrows to move together.
    # Bound the search to three pairs and at most 24 alternatives per arrow.
    pairs = [(a,b) for a,b in combinations(leaders,2) if intersections(a.vertices,b.vertices)]
    for a,b in pairs[:3]:
        others = [l.vertices for l in leaders if l is not a and l is not b]
        def alternatives(leader):
            end = leader.vertices[-1]
            yield leader.vertices
            for start in paths[leader.mark][:8]:
                for factor in (0.25, 0.6, 0.95):
                    elbow = (start[0]+factor*(end[0]-start[0]), end[1])
                    if elbow != start and elbow != end:
                        yield [start,elbow,end]
        def ranked(leader):
            return [(sum(intersections(r,o) for o in others),r) for r in alternatives(leader)]
        left,right = ranked(a),ranked(b)
        cost = left[0][0]+right[0][0]+intersections(a.vertices,b.vertices)
        for lc,lr in left:
            for rc,rr in right:
                trial = lc+rc+intersections(lr,rr)
                if trial < cost:
                    cost,a.vertices,b.vertices = trial,lr,rr
