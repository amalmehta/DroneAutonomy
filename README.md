# Drone Autonomy

A quadrotor that maps unknown rooms with a depth camera, plans with A*, and adapts to payload, wind and motor wear, using seven meta-learning algorithms combined with classical control and planning. Everything runs in simulation, with a plan for real flights on a Holybro X500 V2.

![Two recorded flights: the map built from depth, the final A* plan and the flown track](docs/images/flights.png)

![The same figure-eight with extra payload, wind and a worn motor: fixed gains vs L1 adaptive control](docs/images/tracking.png)

![Adaptation curves for the residual, gain and navigation problems (paper Fig. 2)](docs/images/adaptation_curves.png)

**[Project page: replay the recorded flights and browse the results](https://amalmehta.github.io/DroneAutonomy/)** · **[Paper (PDF)](paper/Where%20Does%20Meta-Learning%20Help%20a%20Quadrotor.pdf)**

| | |
|---|---|
| [Setup, run and use](docs/INSTRUCTIONS.md) | install, train, benchmark, record the demo |
| [System design](docs/SYSTEM-DESIGN.md) | architecture, components, flows, decisions, limits |
| [File structure](docs/FILE-STRUCTURE.md) | what's where |
| [Drone selection](docs/DRONE-SELECTION.md) | which drone to fly the stack on, and the test plan |
| [Paper (PDF)](paper/Where%20Does%20Meta-Learning%20Help%20a%20Quadrotor.pdf) | IEEE conference-format write-up of the study |

Findings, in simulation: a learned residual roughly halves the error of tuned L1 adaptation; meta-learning pays off when it adapts the classical controller's gains (Meta-SGD, 3.5 cm better than non-meta tuning on paired tasks); gradient adaptation at meta-trained step sizes degrades learned navigation planners, and the classical planner is the most reliable on the full stack (73% success over 96 unseen-room flights); every method fails out of distribution.

Checked on real flights: on 15 published flights of a 45 g Crazyflie ([Busetto et al.](https://arxiv.org/abs/2512.14450)), the simulator's lift and drag predict where the drone is half a second later to 11.4 cm if the turning rate is held fixed. With turning forces worked out from the motor speeds, the error is 75.4 cm. Two of three predictions written down first were wrong, and a learned correction didn't help. The controllers have not flown a real drone. Numbers in `results/realflight/`.

Checked in another simulator: with nothing retrained, the learned correction flies in MuJoCo 3.9.0 with 7.5 cm of error, against 13.5 cm for L1 adaptive control retuned there (7.2 and 13.3 cm in this repo's simulator), over 128 unseen drones and 2 training seeds. With the extra load off-centre: 7.9 against 14.8 cm. All three predictions written down first held. MuJoCo used the same estimated mass, motors and drag strength, and only path tracking was tested. Numbers in `results/mujoco/`.
