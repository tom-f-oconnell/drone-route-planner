"""How high a wire could hang over each place on a route if nothing is known of wires there but two limits: no span is longer
than L metres and no support stands taller than H metres over its foot. A wire is under the straight line between the tops of
its two supports, so over a place it is under the highest such line that passes over it, taken over all pairs of places
within L of each other. On flat ground that is H. Over a canyon it is H above the line from rim to rim.

    python -m study.strings route.csv

Prints, for several L and H, how much of the route is under that height plus 10 m, and what flying over it everywhere would ask.
"""

from __future__ import annotations

import sys

import numpy as np

from routeplan.ground import Ground

STEP, WAYS = 30.0, 12


def over(ground: Ground, lat: np.ndarray, lng: np.ndarray, span: float, tall: float) -> np.ndarray:
    """Metres above the sea under which every such wire over each place hangs."""
    ky, kx = 111_132.0, 111_320.0 * np.cos(np.radians(lat.mean()))
    d = np.arange(STEP, span + 1, STEP)
    best = ground(lat, lng) + tall
    for turn in np.arange(WAYS) * np.pi / WAYS:
        east, north = np.sin(turn), np.cos(turn)
        one = ground(lat[:, None] + d * north / ky, lng[:, None] + d * east / kx)  # heights out one way, and the other
        other = ground(lat[:, None] - d * north / ky, lng[:, None] - d * east / kx)
        for i, a in enumerate(d):
            j = d <= span - a + 1e-6
            if j.any():
                best = np.maximum(best, ((one[:, i, None] * d[j] + other[:, j] * a) / (a + d[j])).max(axis=1) + tall)
    return best


def main() -> None:
    rows = np.loadtxt(sys.argv[1], delimiter=",", skiprows=1)
    lat, lng, alt = rows[:, 0], rows[:, 1], rows[:, 2]
    m = np.hypot(np.diff(lat) * 111_132.0, np.diff(lng) * 111_320.0 * np.cos(np.radians(lat.mean())))
    w = np.concatenate([[0], m])  # metres that each row stands for
    g = Ground((lng.min() - 0.05, lat.min() - 0.05, lng.max() + 0.05, lat.max() + 0.05))
    here = g(lat, lng)
    print(f"{w.sum() / 1000:.1f} km, flown {np.percentile(alt - here, 5):.0f} to {np.percentile(alt - here, 95):.0f} m over the ground")
    for span, tall in ((300, 15), (500, 20), (800, 25), (800, 40), (1600, 61)):
        top = over(g, lat, lng, span, tall)
        need = top - here
        under = alt < top + 10
        print(f"spans to {span:4d} m, supports to {tall:2d} m: a wire could be {np.median(need):.0f} m over the ground at the middle place, {np.percentile(need, 95):.0f} m at one in twenty, {need.max():.0f} m at the most. "
              f"The route is within 10 m of that for {w[under].sum() / 1000:.1f} km. Over it by 10 m everywhere would be over 400 ft for {w[need + 10 > 122].sum() / 1000:.1f} km.")


if __name__ == "__main__":
    main()
