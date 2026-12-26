"""Why the unfitted simulator missed by 75 cm. Written after seeing the results, so an explanation, not a test.

    python -m drone_autonomy.realflight_after

Turns off the turning forces worked out from the motor speeds, so the drone keeps the turning rate it started
with, as the benchmark paper's own physics model does. Every start in the 3 test flights.
"""
import json

import numpy as np

from . import realflight as rf


def main():
    test = [rf.load(p) for p in sorted((rf.DATA / "test").glob("*.csv"))]
    drag = json.loads((rf.OUT / "summary.json").read_text())["fitted"]["drag"]
    cases = {"turning off, nothing fitted": ((1, 0, 0), rf.DRAG), "turning off, drag fitted": ((1, 0, 0), drag)}
    out = {}
    for name, (k, d) in cases.items():
        e = [rf.error(rf.rollout(f, s, k, d)[0], rf.truth(f, s))[:, -1] for f in test for s in [rf.starts_of(f)]]
        out[name] = float(np.concatenate(e).mean())
        print(name, round(out[name], 4), flush=True)
    (rf.OUT / "after.json").write_text(json.dumps(out, indent=1) + "\n")


if __name__ == "__main__":
    main()
