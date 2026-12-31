"""Deterministic horizontal geometry for observed thrown-entity rays."""

from __future__ import annotations

from math import atan2, cos, degrees, hypot, sin, sqrt
from typing import Any, Mapping

# An entity position the client sees arrives on the protocol's movement grid
# of 1/4096 block (the observed coordinates sit on that grid). Each end of an
# observed path is then off by at most half a step in x and in z, which is at
# most sqrt(2)/2 step across the path; two ends L blocks apart fix a bearing to
# within sqrt(2) * step / L radians. This is a precision bound, not a choice.
POSITION_STEP = 1.0 / 4096.0


def bearing_resolution_rad(throw: Mapping[str, Any]) -> float | None:
    """How far off the observed bearing of one throw can be, in radians."""
    first, last = throw.get("first_position"), throw.get("last_position")
    if not (isinstance(first, (list, tuple)) and isinstance(last, (list, tuple))
            and len(first) == 3 and len(last) == 3):
        return None
    length = hypot(float(last[0]) - float(first[0]), float(last[2]) - float(first[2]))
    if length <= 0:
        return None
    return sqrt(2.0) * POSITION_STEP / length


def _ray(throw: Mapping[str, Any]) -> tuple[float, float, float, float]:
    # The observed path itself is the ray: the throw's recorded stand is where
    # the Body's client put it, which can sit off the line the entity flew.
    first, last = throw["first_position"], throw["last_position"]
    x, z = float(first[0]), float(first[2])
    dx, dz = float(last[0]) - x, float(last[2]) - z
    length = hypot(dx, dz)
    return x, z, dx / length, dz / length


def _rotate(dx: float, dz: float, angle: float) -> tuple[float, float]:
    return dx * cos(angle) - dz * sin(angle), dx * sin(angle) + dz * cos(angle)


def _cross_point(x1, z1, dx1, dz1, x2, z2, dx2, dz2) -> tuple[float, float] | None:
    cross = dx1 * dz2 - dz1 * dx2
    if cross == 0:
        return None
    qx, qz = x2 - x1, z2 - z1
    along_first = (qx * dz2 - qz * dx2) / cross
    along_second = (qx * dz1 - qz * dx1) / cross
    if along_first < 0 or along_second < 0:
        return None
    return x1 + along_first * dx1, z1 + along_first * dz1


def intersect_thrown_entity_rays(first: Mapping[str, Any], second: Mapping[str, Any]) -> dict[str, object]:
    """Where two observed throws cross, said only as far as their bearings can fix it."""
    sigma1, sigma2 = bearing_resolution_rad(first), bearing_resolution_rad(second)
    if sigma1 is None or sigma2 is None:
        return {"status": "no_observed_path"}
    x1, z1, dx1, dz1 = _ray(first)
    x2, z2, dx2, dz2 = _ray(second)
    resolution = sigma1 + sigma2
    angle = abs(atan2(dx1 * dz2 - dz1 * dx2, dx1 * dx2 + dz1 * dz2))
    qx, qz = x2 - x1, z2 - z1
    apart = hypot(qx, qz)
    mx, mz = dx1 + dx2, dz1 + dz2
    mean = hypot(mx, mz) or 1.0
    sideways = abs(qx * mz - qz * mx) / mean
    common = {
        "throws_apart": apart,
        "throws_apart_sideways": sideways,
        "bearings_apart_degrees": degrees(angle),
        "bearing_resolution_degrees": degrees(max(sigma1, sigma2)),
    }
    if angle <= resolution:
        # Bearings that differ by no more than they can be off are parallel as
        # far as they tell: any crossing lies at least sideways/(angle+resolution)
        # away, and one R blocks away shows only from throws more than
        # R * resolution blocks apart sideways.
        nearest = sideways / (angle + resolution) if angle + resolution > 0 else 0.0
        per_thousand = 1000.0 * resolution
        return {
            "status": "parallel_within_resolution",
            **common,
            "nearest_possible_crossing": nearest,
            "sideways_needed_per_1000_blocks": per_thousand,
            "fact": (f"The two throws were {apart:.1f} blocks apart ({sideways:.2f} sideways across the bearing) "
                     f"with bearings {degrees(angle):.4f} degrees apart, within what a bearing is resolved to "
                     f"(about {degrees(max(sigma1, sigma2)):.4f} degrees each), so no crossing can be read from them; "
                     f"any crossing is at least {nearest:.0f} blocks away. A crossing about R blocks away is "
                     f"readable only from throws more than R x {resolution:.1e} blocks apart sideways "
                     f"({per_thousand:.2f} blocks per 1000 blocks of range)."),
        }
    point = _cross_point(x1, z1, dx1, dz1, x2, z2, dx2, dz2)
    if point is None:
        return {"status": "behind", **common}
    x, z = point
    here = second.get("throw_position")
    hx, hz = (float(here[0]), float(here[2])) if isinstance(here, (list, tuple)) and len(here) == 3 else (x2, z2)
    distance = hypot(x - hx, z - hz)
    # The crossing moves as each bearing turns within its resolution; the
    # extremes bound where it can be.
    spread = 0.0
    ranges = []
    for s1 in (-sigma1, sigma1):
        for s2 in (-sigma2, sigma2):
            ex = _cross_point(x1, z1, *_rotate(dx1, dz1, s1), x2, z2, *_rotate(dx2, dz2, s2))
            if ex is None:
                continue
            spread = max(spread, hypot(ex[0] - x, ex[1] - z))
            ranges.append(hypot(ex[0] - hx, ex[1] - hz))
    near, far = (min(ranges), max(ranges)) if ranges else (distance, distance)
    within = f"up to {spread:.0f} blocks" if spread >= 0.5 else "under a block"
    return {
        "status": "intersection",
        **common,
        "position": [x, z],
        "distance_from_second": distance,
        "uncertainty_blocks": spread,
        "distance_range": [near, far],
        "fact": (f"The two throws cross at x={x:.1f}, z={z:.1f}, about {distance:.0f} blocks from here, "
                 f"uncertain by {within} ({near:.0f} to {far:.0f} blocks away) "
                 f"from bearings resolved to about {degrees(max(sigma1, sigma2)):.4f} degrees."),
    }
