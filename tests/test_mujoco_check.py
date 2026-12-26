"""MuJoCo must be the same drone before its answers mean anything. No trained controller flies here."""
import numpy as np
import pytest

mc = pytest.importorskip("drone_autonomy.mujoco_check")
from drone_autonomy.config import DEFAULT_PLATFORM as PF, GRAVITY  # noqa: E402
from drone_autonomy.dynamics import QuadSim  # noqa: E402
from drone_autonomy.tasks import nominal_tasks, sample_tasks  # noqa: E402


def follow(sim, tasks, ticks=100, seed=3):
    """Open-loop: the same smooth thrust and turn commands for every simulator."""
    sim.rng = np.random.default_rng(seed)
    sim.set_tasks(tasks)
    sim.reset(np.zeros((sim.n, 3)) + [0, 0, 20.0])
    ph = np.random.default_rng(seed).uniform(0, 6, (sim.n, 4))
    path = []
    for k in range(ticks):
        c = np.sin(ph + 0.06 * k * np.arange(1, 5))
        sim.step(PF.hover_thrust * (1 + 0.2 * c[:, 0]), 0.8 * c[:, 1:])
        path.append(sim.p.copy())
    return np.array(path)


def test_same_physics_gives_the_same_flight():
    """With my drag law, MuJoCo lands within a centimetre of my simulator after a second, moving metres."""
    tasks = sample_tasks(16, np.random.default_rng(5))
    a, b = follow(QuadSim(16), tasks), follow(mc.MujocoSim(16, air="linear"), tasks)
    assert np.linalg.norm(a[-1] - a[0], axis=1).mean() > 0.5
    assert np.linalg.norm(a - b, axis=2).max() < 0.01


def test_air_matches_at_two_metres_a_second_and_grows_with_the_square():
    def slowing(wind):
        t = nominal_tasks(1)
        t.wind[:] = [wind, 0, 0]
        s = mc.MujocoSim(1)
        s.set_tasks(t)
        s.reset([[0, 0, 5.0]])
        s.step([PF.hover_thrust], np.zeros((1, 3)))
        return s.acc[0, 0] * PF.mass
    assert slowing(2.0) == pytest.approx(PF.drag_coeff * 2.0, rel=0.02)
    assert slowing(4.0) == pytest.approx(PF.drag_coeff * 8.0, rel=0.03)


def test_off_centre_load_weighs_the_same_and_tips_the_drone():
    t = nominal_tasks(1)
    t.mass_scale[:] = 1.3
    s = mc.MujocoSim(1, load="off")
    s.set_tasks(t)
    m = s.models[0]
    assert m.body_mass.sum() == pytest.approx(1.3 * PF.mass)
    s.reset([[0, 0, 5.0]])
    s.w_int[:] = 0
    s.step([1.3 * PF.hover_thrust], np.zeros((1, 3)))
    assert s.w[0, 1] > 0.005   # the nose drops towards the load


def test_weak_motor_and_hover():
    t = nominal_tasks(2)
    t.motor_eff[1] = 0.8
    s = mc.MujocoSim(2)
    s.set_tasks(t)
    s.reset(np.zeros((2, 3)) + [0, 0, 5.0])
    for _ in range(50):
        s.step(np.full(2, PF.hover_thrust), np.zeros((2, 3)))
    assert abs(s.p[0, 2] - 5) < 1e-3
    assert s.p[1, 2] < 5 - 0.05


def test_cut_and_verdicts():
    base = np.linspace(1, 2, 50)
    c, ci = mc.cut(base, base * 0.7)
    assert c == pytest.approx(0.3) and ci[0] == pytest.approx(0.3)
    r = lambda c, lo: {"cut_vs_l1": c, "ci": [lo, 1]}
    assert mc.verdicts(r(.2, .01), 1.25, r(.3, -.1)) == {"M1": "supported", "M2": "supported", "M3": "can't tell"}
    assert mc.verdicts(r(.04, -.1), 1.6, r(.1, .05)) == {"M1": "refuted", "M2": "refuted", "M3": "can't tell"}


def test_plain_controller_flies_the_loop_in_both():
    """The whole loop runs, and with my drag law and no gusts both simulators agree."""
    t = nominal_tasks(4)
    a, b = mc.fly(t, None, seed=2)[0], mc.fly(t, dict(air="linear"), seed=2)[0]
    assert np.allclose(a, b, atol=0.005)
