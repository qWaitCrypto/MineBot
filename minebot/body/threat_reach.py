"""How the dodge steps; what each creature reaches is the mechanism table's (mob_facts)."""

DODGE_MARGIN = 1.0
# Same timescale as Decision's step_* actions: return control for the next
# frame instead of adding legs when a mob follows. No recovery/replan legs.
DODGE_TIMEOUT_S = 3.0
# The native step fact walks at most this many cells per direction (Java
# MineBotClientBody.STEP_REACH); a dodge leg never goes farther.
DODGE_STEP_REACH = 4


def dodge_paths(origin, facts):
    """Each cell a dodge can walk to, with the cells it crosses on the way:
    along the native step rays (Body fact ``steps``) on the Body's own level.
    The native step ray proves traversal; a dodge stays on level ground and
    never turns a native three-block drop into an escape."""
    paths = {}
    for step in facts.get("steps") or []:
        to = step.get("to") if isinstance(step, dict) else None
        if not isinstance(to, (list, tuple)) or len(to) != 3:
            continue
        x, y, z = (int(value) for value in to)
        dx, dz = x - origin[0], z - origin[2]
        if y != origin[1] or not (dx or dz) or (dx and dz and abs(dx) != abs(dz)):
            continue
        sx, sz = (dx > 0) - (dx < 0), (dz > 0) - (dz < 0)
        path = []
        for index in range(1, max(abs(dx), abs(dz)) + 1):
            cell = (origin[0] + sx * index, origin[1], origin[2] + sz * index)
            path.append(cell)
            paths[cell] = tuple(path)
    return paths
