"""Check saved model-space leader routing independently of the generating plan."""
from itertools import combinations


def crossing(a, b, c, d):
    def side(p, q, r):
        return (q[0]-p[0])*(r[1]-p[1]) - (q[1]-p[1])*(r[0]-p[0])
    return side(a,b,c)*side(a,b,d) < 0 and side(c,d,a)*side(c,d,b) < 0


def review_leaders(native):
    leaders = {}
    for entity in native["model_space"]:
        if entity["type"] == "AcDbLeader":
            coords = entity["geometry"].get("Coordinates")
            if not coords or len(coords) % 3 or len(coords) < 6:
                return {"passed": False, "error": f"Unreadable leader {entity['handle']}"}
            vertices = list(zip(coords[::3], coords[1::3], coords[2::3]))
            if len({p[2] for p in vertices}) > 1:
                continue
            leaders[entity["handle"]] = list(zip(vertices, vertices[1:]))
    issues = []
    for h, k in combinations(leaders, 2):
        for a,b in leaders[h]:
            for c,d in leaders[k]:
                if a[2] == c[2] and crossing(a,b,c,d):
                    issues.append({"code":"CROSSING_LEADERS","handles":[h,k],
                                   "segments":[[a,b],[c,d]]})
    return {"passed": not issues, "leaders_checked":len(leaders), "issues":issues}
