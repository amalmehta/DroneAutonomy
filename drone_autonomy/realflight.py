"""Does the simulator's physics match a real drone, and does a small learned correction help?

    python -m drone_autonomy.realflight --register     # before the data is downloaded
    python -m drone_autonomy.realflight --run          # needs data/realflight/{train,test}/*.csv

Data: the nano-drone benchmark of Busetto et al. (arXiv 2512.14450), real flights of a 45 g Crazyflie with
measured motor speeds: 12 training flights and 3 test flights of a shape never flown in training, at 100 Hz.
github.com/idsia-robotics/nanodrone-sysid-benchmark. It states no license, so the data stays out of this repo.

Test: start from a measured state, feed in the measured motor speeds, let the physics run 0.5 s with no other
information, and compare with where the drone really was. Error is the mean distance, as in the paper.

    naive      the drone stays where it was
    simulator  this repo's rigid-body step, with the drone's published mass, inertia, arm and motor constants and
               this repo's own drag per kilogram. Nothing fitted.
    fitted     the same equations with four numbers fitted on the training flights: thrust, roll and pitch torque,
               yaw torque, drag
    corrected  fitted, plus a small network (one hidden layer of 32) trained on the training flights to predict
               the leftover force and torque

Written down before downloading any flight. What was known: the paper's own table for its test flights at 0.5 s,
naive 0.680 m, its physics model 0.127 m, its best model 0.112 m. Its physics model holds the turning rate fixed.

F1  The unfitted simulator is within 1.5 times the paper's physics model at 0.5 s: under 0.190 m.
    Refuted over twice it, 0.254 m.
F2  The learned correction cuts the fitted simulator's error at 0.5 s by at least 20%, with the 95% interval
    (resampling 2 s stretches of flight) above 0. Refuted under 5%.
F3  Turning is the weak part: giving the fitted simulator the drone's measured attitude at every step cuts its
    error at 0.5 s by at least half. Refuted under 20%.

Check first: my naive error must match the paper's 0.680 m within 3%, or I'm not measuring what they measured and
F1 can't be judged.
"""
import argparse
import hashlib
import json
import time
from pathlib import Path

import numpy as np

from .config import DEFAULT_PLATFORM, GRAVITY
from .dynamics import so3_exp

ROOT = Path(__file__).resolve().parent.parent
DATA, OUT = ROOT / "data" / "realflight", ROOT / "results" / "realflight"
DT, H, SUB = 0.01, 50, 5  # 100 Hz data, 0.5 s ahead, 500 Hz physics as in the simulator
MASS, ARM = 0.045, 0.0353  # kg; m from the centre line to a motor, along x and y
INERTIA = np.array([2.3951e-5, 2.3951e-5, 3.2347e-5])
KF, KM = 3.72e-8, 7.74e-12  # N and N m per (rad/s)^2, from the benchmark's code (its paper prints KM as 7.73e-11)
DRAG = DEFAULT_PLATFORM.drag_coeff / DEFAULT_PLATFORM.mass * MASS
SIGNS = np.array([[1, 1, 1, 1], [-1, -1, 1, 1], [-1, 1, 1, -1], [1, -1, 1, -1]], float)  # the benchmark's motor order
PAPER = {"naive": 0.6797, "physics": 0.1269, "best": 0.1119}
SEED = 0


def quat_to_R(q):
    x, y, z, w = np.moveaxis(q / np.linalg.norm(q, axis=-1, keepdims=True), -1, 0)
    return np.stack([np.stack([1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)], -1),
                     np.stack([2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)], -1),
                     np.stack([2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)], -1)], -2)


def wrench(u, k=(1.0, 1.0, 1.0)):
    """Motor speeds to [thrust, torque x, y, z]; k scales thrust, roll and pitch torque, yaw torque."""
    w = (u ** 2) @ SIGNS.T
    return w * np.array([KF * k[0], KF * ARM * k[1], KF * ARM * k[1], KM * k[2]])


def body_step(p, v, R, w, wr, dt, drag=DRAG, mass=MASS, J=INERTIA, extra=None):
    """One physics step, the same equations and order as dynamics._physics_kernel below its motors.
    extra: leftover acceleration and angular acceleration in the body frame, (n, 6)."""
    a = R[..., :, 2] * wr[:, :1] / mass - drag / mass * v
    a[:, 2] -= GRAVITY
    dw = (wr[:, 1:] - np.cross(w, J * w)) / J
    if extra is not None:
        a = a + np.einsum("nij,nj->ni", R, extra[:, :3])
        dw = dw + extra[:, 3:]
    v = v + a * dt
    p = p + v * dt
    w = w + dw * dt
    return p, v, R @ so3_exp(w * dt), w


def features(v, R, w, u):
    """What the correction sees, in the body frame: velocity, turning rate, motor speeds, which way is down."""
    return np.concatenate([np.einsum("nji,nj->ni", R, v), w / 5, u / 2000 - 1, R[:, 2, :]], 1)


def rollout(f, starts, k=(1, 1, 1), drag=DRAG, net=None, horizon=H, true_attitude=False):
    """Predict `horizon` steps from each start with only the measured motor speeds. Returns p, v: (n, h, 3)."""
    p, v, R, w = f["p"][starts], f["v"][starts], f["R"][starts], f["w"][starts]
    P, V, W = [], [], []
    for t in range(horizon):
        u = f["u"][starts + t]
        wr = wrench(u, k)
        if true_attitude:
            R, w = f["R"][starts + t], f["w"][starts + t]
        extra = net(features(v, R, w, u)) if net else None
        for _ in range(SUB):
            p, v, R, w = body_step(p, v, R, w, wr, DT / SUB, drag, extra=extra)
        P.append(p); V.append(v); W.append(w)
    return np.stack(P, 1), np.stack(V, 1), np.stack(W, 1), R


def starts_of(f, every=1, horizon=H):
    return np.arange(0, len(f["p"]) - horizon, every)


def truth(f, starts, key="p", horizon=H):
    return f[key][starts[:, None] + 1 + np.arange(horizon)]


def error(pred, true):
    """Mean distance at each step ahead."""
    return np.linalg.norm(pred - true, axis=-1)


# ------------------------------------------------------------------ fitting
def fit_constants(flights):
    """Thrust, roll and pitch torque, yaw torque and drag that best predict 0.1 s ahead in training."""
    st = [starts_of(f, 25, 10) for f in flights]

    def miss(x):
        out = []
        for f, s in zip(flights, st):
            _, v, w, _ = rollout(f, s, x[:3], abs(x[3]) * DRAG, horizon=10)
            out += [(v[:, -1] - f["v"][s + 10]).ravel() / 0.1, (w[:, -1] - f["w"][s + 10]).ravel() / 1.0]
        return np.concatenate(out)

    x = np.ones(4)
    for _ in range(12):  # Gauss-Newton, with large misses counted less (Huber)
        r = miss(x)
        J = np.stack([(miss(x + 1e-3 * e) - r) / 1e-3 for e in np.eye(4)], 1)
        s = 1.35 * 1.4826 * np.median(np.abs(r)) + 1e-9
        W = np.minimum(1, s / np.maximum(np.abs(r), 1e-12))[:, None]
        step = np.linalg.solve(J.T @ (W * J) + 1e-9 * np.eye(4), -J.T @ (W[:, 0] * r))
        x = x + step
        if np.abs(step).max() < 1e-5:
            break
    return [float(a) for a in x[:3]], float(abs(x[3]) * DRAG)


def fit_net(flights, k, drag, span=5, epochs=300):
    """Train the correction on what the fitted physics misses over 0.05 s. Last tenth of each flight picks the epoch."""
    import torch

    X, Y, hold = [], [], []
    for f in flights:
        s = starts_of(f, 1, span)
        _, v, w, _ = rollout(f, s, k, drag, horizon=span)
        a = (f["v"][s + span] - v[:, -1]) / (span * DT)
        X.append(features(f["v"][s], f["R"][s], f["w"][s], f["u"][s]))
        Y.append(np.concatenate([np.einsum("nji,nj->ni", f["R"][s], a), (f["w"][s + span] - w[:, -1]) / (span * DT)], 1))
        hold.append(np.arange(len(s)) > 0.9 * len(s))
    X, Y, hold = np.concatenate(X), np.concatenate(Y), np.concatenate(hold)
    mx, sx = X[~hold].mean(0), X[~hold].std(0) + 1e-6
    my, sy = Y[~hold].mean(0), Y[~hold].std(0) + 1e-6
    torch.manual_seed(SEED); torch.set_num_threads(2)
    m = torch.nn.Sequential(torch.nn.Linear(X.shape[1], 32), torch.nn.Tanh(), torch.nn.Linear(32, 6))
    x, y = torch.tensor((X - mx) / sx, dtype=torch.float32), torch.tensor((Y - my) / sy, dtype=torch.float32)
    tr, ho = torch.tensor(np.flatnonzero(~hold)), torch.tensor(np.flatnonzero(hold))
    opt, best = torch.optim.Adam(m.parameters(), 3e-3, weight_decay=1e-5), (np.inf, None)
    for _ in range(epochs):
        for b in tr[torch.randperm(len(tr))].split(4096):
            opt.zero_grad(); torch.nn.functional.huber_loss(m(x[b]), y[b]).backward(); opt.step()
        with torch.no_grad():
            e = float(torch.nn.functional.huber_loss(m(x[ho]), y[ho]))
        if e < best[0]:
            best = (e, [q.detach().numpy().copy() for q in m.parameters()])
    A, a, B, b = [q.astype(float) for q in best[1]]
    return lambda z: (np.tanh((z - mx) / sx @ A.T + a) @ B.T + b) * sy + my


# ------------------------------------------------------------------ data and scoring
def load(path):
    d = np.genfromtxt(path, delimiter=",", names=True)
    col = lambda *n: np.stack([d[c] for c in n], 1)
    return dict(name=Path(path).stem, p=col("x", "y", "z"), v=col("vx", "vy", "vz"), w=col("wx", "wy", "wz"),
                R=quat_to_R(col("qx", "qy", "qz", "qw")), u=col("m1_rads", "m2_rads", "m3_rads", "m4_rads"))


def blocks(errs, resamples=2000, size=200):
    """Resampled means over 2 s stretches of the test flights: {name: (resamples,)}, the same draws for each name."""
    rng = np.random.default_rng(SEED)
    names = list(errs)
    chunks = [np.array([[c.sum(), len(c)] for e in errs[n] for c in np.split(e, range(size, len(e), size))]) for n in names]
    draw = rng.integers(0, len(chunks[0]), (resamples, len(chunks[0])))
    return {n: c[draw, 0].sum(1) / c[draw, 1].sum(1) for n, c in zip(names, chunks)}


def cut(errs, a, b):
    """How much smaller b's error is than a's, with a 95% interval."""
    m = {n: np.concatenate(errs[n]).mean() for n in (a, b)}
    r = blocks({n: errs[n] for n in (a, b)})
    return float(1 - m[b] / m[a]), [float(q) for q in np.percentile(1 - r[b] / r[a], [2.5, 97.5])]


def verdict(value, bar, fail, low=None):
    if value >= bar and (low is None or low > 0):
        return "supported"
    return "refuted" if value < fail else "can't tell"


def run(train, test):
    k, drag = fit_constants(train)
    net = fit_net(train, k, drag)
    models = {"naive": None, "simulator": {}, "fitted": dict(k=k, drag=drag), "corrected": dict(k=k, drag=drag, net=net),
              "true attitude": dict(k=k, drag=drag, true_attitude=True)}
    last, table = {}, {}
    for name, kw in models.items():
        e = []
        for f in test:
            s = starts_of(f)
            pred = np.repeat(f["p"][s][:, None], H, 1) if kw is None else rollout(f, s, **kw)[0]
            e.append(error(pred, truth(f, s)))
        last[name] = [x[:, -1] for x in e]
        table[name] = {f"{h * 10} ms": float(np.concatenate(e)[:, h - 1].mean()) for h in (1, 10, 50)}
    at = {n: table[n]["500 ms"] for n in table}
    same = abs(at["naive"] / PAPER["naive"] - 1) <= 0.03
    f2, ci2 = cut(last, "fitted", "corrected")
    f3, ci3 = cut(last, "fitted", "true attitude")
    ratio = at["simulator"] / PAPER["physics"]
    return {"error_m": table, "paper_500ms": PAPER, "fitted": {"thrust, roll and pitch, yaw": k, "drag": drag},
            "naive_matches_paper": bool(same),
            "F1": {"times_paper_physics": ratio, "verdict": "can't tell" if not same else
                   "supported" if ratio <= 1.5 else "refuted" if ratio > 2 else "can't tell"},
            "F2": {"cut": f2, "ci": ci2, "verdict": verdict(f2, 0.20, 0.05, ci2[0])},
            "F3": {"cut": f3, "ci": ci3, "verdict": verdict(f3, 0.50, 0.20)}}


def digest():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--register", action="store_true")
    ap.add_argument("--run", action="store_true")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    note = OUT / "registered.txt"
    if a.register:
        if any(DATA.glob("*/*.csv")):
            raise SystemExit("the data is already here; too late to register")
        note.write_text(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {digest()}  drone_autonomy/realflight.py\n")
        print(note.read_text())
    if a.run:
        if digest() not in note.read_text():
            raise SystemExit("this file changed after it was registered")
        train, test = ([load(p) for p in sorted((DATA / d).glob("*.csv"))] for d in ("train", "test"))
        assert (len(train), len(test)) == (12, 3), (len(train), len(test))
        res = run(train, test)
        (OUT / "summary.json").write_text(json.dumps(res, indent=1) + "\n")
        print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
