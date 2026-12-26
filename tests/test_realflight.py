import numpy as np

from drone_autonomy import realflight as rf
from drone_autonomy.config import Timing
from drone_autonomy.dynamics import QuadSim


def flight(seconds=20, seed=0, k=(1, 1, 1), drag=rf.DRAG, side=None):
    """A made-up flight: motor speeds that keep a drone roughly level, run through the physics."""
    rng = np.random.default_rng(seed)
    n = int(seconds / rf.DT)
    hover = np.sqrt(rf.MASS * rf.GRAVITY / 4 / rf.KF / k[0])
    p, v, R, w = np.zeros((1, 3)), np.zeros((1, 3)), np.eye(3)[None], np.zeros((1, 3))
    log = {q: [] for q in "pvRwu"}
    goal = np.zeros(3)
    for t in range(n):
        if t % 40 == 0:
            goal = np.r_[rng.normal(0, 0.25, 2), 0]
        tilt = np.cross(R[0].T @ np.array([0, 0, 1.0]), [0, 0, 1])
        tau = rf.INERTIA * (-150 * tilt * 1.0 + 60 * goal - 25 * w[0])
        f = np.linalg.solve(rf.SIGNS * np.array([1, rf.ARM * k[1], rf.ARM * k[1], rf.KM / rf.KF * k[2]])[:, None],
                            np.r_[rf.KF * hover ** 2 * 4 * (1 - 0.3 * v[0, 2]), tau * [1, 1, 0]])
        u = np.sqrt(np.clip(f, rf.KF * 1e5, None) / rf.KF)[None]
        for q, x in zip("pvRwu", (p, v, R, w, u)):
            log[q].append(x[0])
        for _ in range(rf.SUB):
            extra = None if side is None else np.array([[side, 0, 0, 0, 0, 0]])
            p, v, R, w = rf.body_step(p, v, R, w, rf.wrench(u, k), rf.DT / rf.SUB, drag, extra=extra)
    return {"name": str(seed), **{q: np.array(x) for q, x in log.items()}}


def test_same_physics_as_the_simulator():
    """body_step is the simulator's own step: same motor thrusts in, same motion out."""
    sim = QuadSim(3, timing=Timing(physics_dt=0.01, control_dt=0.01), seed=1)
    rng = np.random.default_rng(0)
    sim.reset(np.zeros((3, 3)) + [0, 0, 50], v=rng.normal(0, 1, (3, 3)))
    for _ in range(40):
        before = [np.array(x) for x in (sim.p, sim.v, sim.R, sim.w)]
        sim.step(sim.pf.hover_thrust * rng.uniform(0.7, 1.3, 3), rng.normal(0, 1, (3, 3)))
        wr = (sim.f_motor * sim.eff) @ sim.M.T
        p, v, R, w = rf.body_step(*before, wr, 0.01, sim.kdrag[0], sim.mass[0], sim.J[0])
        for a, b in zip((p, v, R, w), (sim.p, sim.v, sim.R, sim.w)):
            np.testing.assert_allclose(a, b, atol=1e-9)


def test_quaternions():
    a = 0.3
    np.testing.assert_allclose(rf.quat_to_R(np.array([[0, 0, np.sin(a), np.cos(a)]]))[0],
                               rf.so3_exp(np.array([[0, 0, 2 * a]]))[0], atol=1e-12)


def test_perfect_physics_predicts_perfectly():
    f = flight(5)
    s = rf.starts_of(f)
    assert rf.error(rf.rollout(f, s)[0], rf.truth(f, s)).max() < 1e-9
    assert np.abs(f["R"][:, 2, 2]).min() > 0.5  # the made-up drone stays upright


def test_recovers_the_constants():
    k, drag = rf.fit_constants([flight(12, i, (0.9, 1.2, 1), 2 * rf.DRAG) for i in range(2)])
    np.testing.assert_allclose(k[:2], [0.9, 1.2], rtol=0.02)
    np.testing.assert_allclose(drag, 2 * rf.DRAG, rtol=0.1)


def test_correction_finds_a_missing_force_and_nothing_else():
    """With a steady sideways push the physics can't see, the correction helps; with none, it doesn't pretend to."""
    train, test = [flight(20, i, side=0.6) for i in range(3)], flight(10, 9, side=0.6)
    s = rf.starts_of(test, 5)
    net = rf.fit_net(train, (1, 1, 1), rf.DRAG, epochs=60)
    plain, fixed = (rf.error(rf.rollout(test, s, net=n)[0], rf.truth(test, s))[:, -1].mean() for n in (None, net))
    assert fixed < 0.4 * plain


def test_verdicts():
    assert rf.verdict(0.3, 0.2, 0.05, 0.1) == "supported" and rf.verdict(0.3, 0.2, 0.05, -0.1) == "can't tell"
    assert rf.verdict(0.01, 0.2, 0.05, -0.1) == "refuted"
    e = {"a": [np.full(1000, 1.0)], "b": [np.full(1000, 0.5)]}
    c, ci = rf.cut(e, "a", "b")
    assert abs(c - 0.5) < 1e-9 and abs(ci[0] - 0.5) < 1e-9


def test_reads_the_benchmark_files_and_scores_them(tmp_path, monkeypatch):
    """The whole path on made-up flights: CSV in, every number and verdict out."""
    f = flight(5)
    a = np.arange(len(f["p"])) * 0
    q = np.stack([a, a, np.sin(0.1 + a), np.cos(0.1 + a)], 1)
    cols = "t,x,y,z,vx,vy,vz,qx,qy,qz,qw,wx,wy,wz,m1_rads,m2_rads,m3_rads,m4_rads"
    np.savetxt(tmp_path / "x.csv", np.column_stack([a, f["p"], f["v"], q, f["w"], f["u"]]), delimiter=",", header=cols, comments="")
    g = rf.load(tmp_path / "x.csv")
    np.testing.assert_allclose(g["u"], f["u"])
    np.testing.assert_allclose(g["R"][0], rf.so3_exp(np.array([[0, 0, 0.2]]))[0], atol=1e-9)
    keep = rf.fit_net
    monkeypatch.setattr(rf, "fit_net", lambda fl, k, d: keep(fl, k, d, epochs=5))
    res = rf.run([flight(6, 1), flight(6, 2)], [f])
    assert res["error_m"]["simulator"]["500 ms"] < 1e-6 < res["error_m"]["naive"]["500 ms"]
    assert not res["naive_matches_paper"] and res["F1"]["verdict"] == "can't tell"
    assert res["F2"]["verdict"] == "refuted"  # nothing was missing, so nothing to correct
