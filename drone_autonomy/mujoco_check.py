"""Do the controllers still work in a simulator I didn't write?

The learned correction was trained, and the L1 controller tuned, in this repo's
own simulator (dynamics.py). Here both fly in MuJoCo with nothing retrained:
the same drone, tasks, reference paths and flight computer, with MuJoCo doing
the physics. What changes:

  physics   MuJoCo's rigid body and integrator; four rotors as actuators that push at
            their own positions, with MuJoCo's motor filter
  air       MuJoCo's fluid model, which pushes with the square of the airspeed (mine is
            proportional to it). Its density is set so both push equally hard at 2 m/s,
            level flight's top reference speed
  payload   in the "off-centre load" setting, extra weight is a separate box 10 cm
            below and 5 cm ahead of the centre (mine just makes the drone heavier)

L1 gets one advantage: its two settings are tuned again inside MuJoCo.

Predictions, written before any controller flew in MuJoCo. Error is the mean over 128 drones it
never trained on, two flights each, averaged over the two trained seeds:

  M1  In MuJoCo the learned correction's error is at least 20% below the retuned L1's, with the
      95% interval above 0. Refuted if the cut is under 5%.
  M2  The correction's error in MuJoCo is at most 1.25 times its error in my simulator on the same
      drones and paths. Refuted above 1.5 times.
  M3  With the load off-centre, the cut against L1 (retuned for that too) is still at least 20%,
      interval above 0. Refuted under 5%.

  python -m drone_autonomy.mujoco_check --register   lock this file in
  python -m drone_autonomy.mujoco_check --run        writes results/mujoco/summary.json
"""
import argparse
import hashlib
import json
import time
from pathlib import Path

import mujoco
import numba as nb
import numpy as np
import torch

from . import control
from .config import DEFAULT_PLATFORM, DEFAULT_TIMING, GRAVITY
from .dynamics import GUST_TAU, QuadSim, mixer
from .envs.tracking import TrackingEnv
from .tasks import fixed_eval_tasks, sample_tasks

OUT = Path("results/mujoco")
MATCH_SPEED = 2.0              # m/s, where both air models push equally hard
LOAD_AT = (0.05, 0.0, -0.10)   # m, off-centre load
LOAD_HALF = 0.04               # m, half the load's width
GRID = [(p, c) for p in (5.0, 10.0, 20.0, 40.0) for c in (2.0, 5.0, 10.0, 20.0, 40.0)]
SETTINGS = {"mujoco": dict(air="square", load="centre"), "off-centre load": dict(air="square", load="off")}


def body_box(m, J):
    """MuJoCo's equivalent box for a body: full side lengths."""
    J = np.asarray(J)
    return np.sqrt(6 * (J.sum() - 2 * J) / m)


def model_for(pf, m, J, eff, density, extra):
    """One drone. extra > 0 hangs that many kilograms off-centre."""
    a = pf.arm_length / np.sqrt(2)
    rotors = [(a, -a, 1), (-a, a, 1), (a, a, -1), (-a, -a, -1)]   # x, y, yaw direction
    sites = "".join(f'<site name="r{i}" pos="{x} {y} 0"/>' for i, (x, y, _) in enumerate(rotors))
    acts = "".join(f'<general site="r{i}" gear="0 0 1 0 0 {s * pf.yaw_moment_coeff}" dyntype="filterexact" '
                   f'dynprm="{pf.motor_tau}" gainprm="{eff[i]}" biastype="none"/>' for i, (_, _, s) in enumerate(rotors))
    I = extra * (2 * LOAD_HALF) ** 2 / 6
    load = (f'<body pos="{LOAD_AT[0]} {LOAD_AT[1]} {LOAD_AT[2]}"><inertial pos="0 0 0" mass="{extra}" '
            f'diaginertia="{I} {I} {I}"/></body>') if extra > 0 else ""
    return mujoco.MjModel.from_xml_string(
        f'<mujoco><option timestep="0.002" integrator="implicitfast" gravity="0 0 {-GRAVITY}" density="{density}"/>'
        f'<worldbody><body><freejoint/><inertial pos="0 0 0" mass="{m}" diaginertia="{J[0]} {J[1]} {J[2]}"/>'
        f'{sites}{load}</body></worldbody><actuator>{acts}</actuator></mujoco>')


class MujocoSim(QuadSim):
    """QuadSim's interface, with MuJoCo underneath. air='linear' uses my drag law instead, for checking."""

    def __init__(self, *args, air="square", load="centre", **kw):
        self.air, self.load = air, load
        super().__init__(*args, **kw)

    def set_tasks(self, tasks):
        super().set_tasks(tasks)
        pf = self.pf
        box = body_box(pf.mass, self.J_nom)
        self.models, self.data = [], []
        for i in range(self.n):
            density = 0.0
            if self.air == "square":   # 0.5 rho A v^2 = k v at MATCH_SPEED
                density = self.kdrag[i] / (0.5 * box[1] * box[2] * MATCH_SPEED)
            extra = pf.mass * (tasks.mass_scale[i] - 1) if self.load == "off" else 0.0
            m, J = (pf.mass, self.J_nom) if extra > 0 else (self.mass[i], self.J[i])
            M = model_for(pf, m, J, self.eff[i], density, extra)
            self.models.append(M)
            self.data.append(mujoco.MjData(M))

    def reset(self, p, yaw=None, v=None):
        super().reset(p, yaw, v)
        self.act = self.f_motor.copy()   # commanded thrust the motors have reached

    def step(self, thrust_cmd, rate_cmd):
        cmd = np.concatenate([np.asarray(thrust_cmd, float).reshape(-1, 1), rate_cmd], 1)
        self.cmd_buf = np.roll(self.cmd_buf, 1, axis=0)
        self.cmd_buf[0] = cmd
        applied = self.cmd_buf[self.lat, np.arange(self.n)]
        sub, dt, pf = self.tm.substeps, self.tm.physics_dt, self.pf
        noise = self.rng.standard_normal((self.n, sub, 3))
        sq = self.tasks.gust_std * np.sqrt(2 * dt / GUST_TAU)
        for m, d, i in zip(self.models, self.data, range(self.n)):
            d.qpos[:3] = self.p[i]
            mujoco.mju_mat2Quat(d.qpos[3:7], self.R[i].ravel())
            d.qvel[:3], d.qvel[3:] = self.v[i], self.w[i]
            d.act[:] = self.act[i]
        v0 = self.v.copy()
        for s in range(sub):
            f = flight_computer(self.w, self.w_int, applied, self.J_nom, self.Minv, np.array(pf.rate_gain),
                                pf.rate_int_gain, pf.max_rate, pf.max_motor_thrust, dt)
            self.gust += -self.gust * (dt / GUST_TAU) + sq[:, None] * noise[:, s]
            air = self.tasks.wind + self.gust
            for i, (m, d) in enumerate(zip(self.models, self.data)):
                d.ctrl[:] = f[i]
                if self.air == "square":
                    m.opt.wind[:] = air[i]
                else:
                    d.xfrc_applied[1, :3] = -self.kdrag[i] * (d.qvel[:3] - air[i])
                mujoco.mj_step(m, d)
                self.w[i] = d.qvel[3:]
        for i, d in enumerate(self.data):
            self.p[i], self.v[i], self.act[i] = d.qpos[:3], d.qvel[:3], d.act
            R = np.empty(9)
            mujoco.mju_quat2Mat(R, d.qpos[3:7])
            self.R[i] = R.reshape(3, 3)
        self.acc = (self.v - v0) / self.tm.control_dt
        self.t += self.tm.control_dt


@nb.njit(cache=True)
def flight_computer(w, w_int, cmd, J, Minv, kp, ki, max_rate, f_max, dt):
    """The onboard rate loop and motor mixing from dynamics.py: rate commands to four motor commands."""
    n = w.shape[0]
    out = np.empty((n, 4))
    for i in range(n):
        T = cmd[i, 0]
        tau = np.empty(3)
        Jw = J * w[i]
        gyro = (w[i, 1] * Jw[2] - w[i, 2] * Jw[1], w[i, 2] * Jw[0] - w[i, 0] * Jw[2], w[i, 0] * Jw[1] - w[i, 1] * Jw[0])
        for k in range(3):
            wc = min(max(cmd[i, 1 + k], -max_rate), max_rate)
            w_int[i, k] = min(max(w_int[i, k] + (wc - w[i, k]) * dt, -0.5), 0.5)
            tau[k] = J[k] * (kp[k] * (wc - w[i, k]) + ki * w_int[i, k]) + gyro[k]
        yaw = 1.0
        for m in range(4):
            frp = Minv[m, 0] * T + Minv[m, 1] * tau[0] + Minv[m, 2] * tau[1]
            fy = Minv[m, 3] * tau[2]
            if frp + fy > f_max and fy > 0:
                yaw = min(yaw, max(0.0, (f_max - frp) / fy))
            elif frp + fy < 0 and fy < 0:
                yaw = min(yaw, max(0.0, -frp / fy))
        for m in range(4):
            out[i, m] = Minv[m, 0] * T + Minv[m, 1] * tau[0] + Minv[m, 2] * tau[1] + yaw * Minv[m, 3] * tau[2]
        hi, lo, shift = out[i].max(), out[i].min(), 0.0
        if hi > f_max and lo >= 0:
            shift = max(f_max - hi, -lo)
        elif lo < 0 and hi <= f_max:
            shift = min(-lo, f_max - hi)
        for m in range(4):
            out[i, m] = min(max(out[i, m] + shift, 0.0), f_max)
    return out


class Residual:
    """A trained correction, flown as the benchmark flies it: its average action, no noise."""

    def __init__(self, seed):
        from .methods import build
        self.m = build("tracking_residual", "dr", seed, warm=False)
        self.m.load_state_dict(torch.load(f"runs/tracking_residual/dr/seed{seed}/checkpoint.pt"))

    @torch.no_grad()
    def __call__(self, obs):
        return self.m.policy.act(self.m.shared_params(), torch.as_tensor(obs), True).numpy()


def fly(tasks, sim=None, policy=None, l1=None, seed=0):
    """Root-mean-square error of each flight, in metres. sim=None is my own simulator."""
    if l1 is not None:
        control.L1_AS, control.L1_CUTOFF = l1
    env = TrackingEnv(len(tasks), mode="residual", adaptive=l1 is not None)
    if sim is not None:
        env.sim = MujocoSim(len(tasks), DEFAULT_PLATFORM, DEFAULT_TIMING, seed=1, **sim)
    obs = env.reset(tasks, seed=seed)
    for _ in range(env.horizon):
        obs, *_ = env.step(None if policy is None else policy(obs))
    m = env.metrics()
    return m["rmse"], m["crashed"]


def tune(sim):
    """L1's best pole and filter on 32 training drones, the grid used in my simulator."""
    tasks = sample_tasks(32, np.random.default_rng(0), "train")
    scores = {g: float(fly(tasks, sim, l1=g)[0].mean()) for g in GRID}
    return min(scores, key=scores.get), {f"{p:g}, {c:g}": s for (p, c), s in scores.items()}


def cut(base, new, n_boot=10000):
    """Share of the error removed, and its 95% interval over drones."""
    i = np.random.default_rng(0).integers(0, len(base), (n_boot, len(base)))
    r = 1 - new[i].mean(1) / base[i].mean(1)
    return float(1 - new.mean() / base.mean()), [float(q) for q in np.percentile(r, [2.5, 97.5])]


def run(n=128, flights=2, seeds=(0, 1)):
    tasks = fixed_eval_tasks(n, "test").repeat(flights)
    per_drone = lambda x: np.asarray(x, float).reshape(n, flights).mean(1)
    policies = [Residual(s) for s in seeds]
    out, err = {}, {}
    for name, sim in {"mine": None, **SETTINGS}.items():
        l1, grid = tune(sim) if sim else ((10.0, 40.0), None)
        rows = {"plain": fly(tasks, sim, seed=1000), "L1": fly(tasks, sim, l1=l1, seed=1000)}
        corr = [fly(tasks, sim, p, seed=1000) for p in policies]
        rows["learned"] = tuple(np.mean([c[k] for c in corr], 0) for k in (0, 1))
        err[name] = {k: per_drone(v[0]) for k, v in rows.items()}
        c, ci = cut(err[name]["L1"], err[name]["learned"])
        out[name] = {"error_cm": {k: float(v.mean() * 100) for k, v in err[name].items()},
                     "learned_cm_by_seed": [float(x[0].mean() * 100) for x in corr],
                     "crashed": {k: float(v[1].mean()) for k, v in rows.items()},
                     "l1_settings": l1, "l1_grid_m": grid, "cut_vs_l1": c, "ci": ci}
        print(name, json.dumps({k: v for k, v in out[name].items() if k != "l1_grid_m"}), flush=True)
    ratio = float(err["mujoco"]["learned"].mean() / err["mine"]["learned"].mean())
    out["verdicts"] = verdicts(out["mujoco"], ratio, out["off-centre load"])
    out["times_my_simulator"] = ratio
    return out


def verdicts(mj, ratio, off):
    def beat(r):
        return "supported" if r["cut_vs_l1"] >= 0.20 and r["ci"][0] > 0 else \
            "refuted" if r["cut_vs_l1"] < 0.05 else "can't tell"
    return {"M1": beat(mj), "M2": "supported" if ratio <= 1.25 else "refuted" if ratio > 1.5 else "can't tell",
            "M3": beat(off)}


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
        if (OUT / "summary.json").exists():
            raise SystemExit("already run; too late to register")
        note.write_text(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {digest()}  drone_autonomy/mujoco_check.py\n")
        print(note.read_text())
    if a.run:
        if digest() not in note.read_text():
            raise SystemExit("this file changed after it was registered")
        torch.set_num_threads(1)
        res = run()
        (OUT / "summary.json").write_text(json.dumps(res, indent=1) + "\n")
        print(json.dumps(res["verdicts"]))


if __name__ == "__main__":
    main()
