# Instructions

## Setup

Needs Python 3.10+ and [uv](https://docs.astral.sh/uv/) (or plain `pip`). Everything runs on a CPU; no GPU is used.

```bash
uv venv --python 3.11 .venv
uv pip install --python .venv/bin/python -e ".[test]"
```

On an Intel Mac, PyTorch wheels stop at 2.2.2 and need `numpy<2`, which `pyproject.toml` already pins. Numba 0.60 is the last release with Intel-Mac wheels; if `uv` tries to build a newer `llvmlite` from source, install `numba==0.60.0` explicitly.

## Check it works

```bash
.venv/bin/python -m pytest -q tests
```

Ten tests cover hover and free fall, controller convergence, the task splits, depth ray-casting, collision checks, occupancy mapping, A* and a Meta-SGD second-order step. They take about a minute.

## Record the website demo

```bash
.venv/bin/drone-autonomy demo
```

This flies the full classical stack (depth camera → occupancy map → A* → local planner → controller) through four rooms and writes `website/data/demo.json`. To view the site locally:

```bash
python3 -m http.server 8765 --directory website
```

Then open http://localhost:8765.

## Train

One run:

```bash
.venv/bin/drone-autonomy train --problem tracking_residual --method maml --seed 0
```

- Problems: `tracking_residual` (combo 1: meta-learned residual on the classical controller), `tracking_gains` (combo 2: meta-learned controller gains), `navigation` (combo 3: meta-RL local planner).
- Methods: `maml`, `fomaml`, `anil`, `metasgd`, `reptile`, `pearl`, `rl2`, the domain-randomised baseline `dr`, and `e2e_dr` (end-to-end, navigation only). `drone_autonomy/methods.py` lists which methods apply to which problem and their iteration budgets.

Many runs in parallel (one single-threaded process per run):

```bash
.venv/bin/drone-autonomy sweep --problems tracking_residual tracking_gains --seeds 0 1 --workers 12
```

Checkpoints and JSON-lines logs go to `runs/<problem>/<method>/seed<k>/`. Add `--skip-done` to resume a sweep.

## Benchmark

```bash
.venv/bin/drone-autonomy bench --problems tracking_residual tracking_gains navigation --seeds 0 1
```

Scores every method (trained checkpoints from `runs/`) on fixed held-out and out-of-distribution tasks and writes `results/<problem>/<method>_seed<k>.json`. Navigation methods are also scored on the full online-mapping stack, which is slow. `--methods` limits the set; `--quick` uses a handful of tasks for a smoke test.

## Figures

```bash
.venv/bin/drone-autonomy figures
```

This regenerates `docs/images/` from the recorded flights and, once `results/` exists, the adaptation figures, `results/summary.json` and the website's `data/results.json`.

## Real flights

Put the 12 `data/train/*.csv` and 3 `data/test/*.csv` files of the [nano-drone benchmark](https://github.com/idsia-robotics/nanodrone-sysid-benchmark) (29 MB, no license stated, so not copied here) in `data/realflight/train` and `data/realflight/test`. Then:

```bash
.venv/bin/python -m drone_autonomy.realflight --run     # the three predictions; refuses to run if the file changed after they were registered
.venv/bin/python -m drone_autonomy.realflight_after     # why the unfitted simulator missed, found afterwards
```

The yaw torque sign follows the benchmark's code, which is the reverse of its paper and of the flights. It makes no difference to the error reported here.

## Paper

```bash
.venv/bin/python paper/drone-autonomy/figures_scripts/make_all.py paper/drone-autonomy/ieee-conf
```

Regenerates every number, table and figure in the paper from `results/`. Then compile from `paper/drone-autonomy/ieee-conf/`:

```bash
tectonic -Z search-path=template main.tex
```

Then copy the PDF and its main figure into the website:

```bash
scripts/export_web_assets.sh
```

## Website

`.github/workflows/pages.yml` publishes `website/` to GitHub Pages on every push to `main` that touches it.

## In MuJoCo

```bash
.venv/bin/pip install mujoco==3.9.0
.venv/bin/python -m drone_autonomy.mujoco_check --run     # the three predictions; refuses to run if the file changed after they were registered
```
