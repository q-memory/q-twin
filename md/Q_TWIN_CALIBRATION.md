# q-twin-calibration — what the private plug-in must provide

| | |
|---|---|
| **Owner** | The founder (Q-Memory) |
| **Version** | **0.0.1 · 2026-12-10 · first version**, started with the backend task board ([`BACKEND_TASKS.md`](BACKEND_TASKS.md)) |
| **State** | The repository `q-twin-calibration` does not exist yet. The founder creates it at the end of the backend project, from the list in §4 |
| **What this is** | A running list. Each backend task that finds something the plug-in must do adds a row to §4 |
| **Kept in** | This repository, which is public. So this document says what the engine needs from the plug-in and nothing about how the method works |

---

## 1. What the plug-in is

- A private repository that holds the company's own calibration method, as a Python package.
- The engine finds it through the entry point group `qtwin.calibration`. It never imports it by name.
- It is installed only into the company's own image. The public engine runs without it: a pack that asks for the method then runs with ideal calibration and says so in its report.

---

## 2. Where the line runs

| Public, in `q-twin` | Private, in `q-twin-calibration` |
|---|---|
| The method registry and `get(name)` | The company's method: fitting a chip model from measured powers |
| `ideal` calibration | Programming a target on a fitted chip |
| The published local-variance method | Refitting after drift |
| The chip model data classes | Finding the phases that match a target |
| ⏳ The forward model (O-1) | |

---

## 3. What the studies ask of a method today

From the internal archive, by purpose. The exact interface is written here when task C-04 defines it.

| Call, by purpose | Used by |
|---|---|
| Fit a chip model from measured powers | The virtual-chip helper, so every study that calibrates |
| Program a target on a fitted chip | S-2, S-3, S-4, S-5, S-7 |
| Refit the phase offsets after drift | S-5 |
| Find the phases that match a target | S-4 |
| Forward model: the powers a chip gives for given settings | The virtual-chip helper (it makes the simulated measurement) and the S-2 tests. See O-1 |

---

## 4. Needs

Status: ⬜ open · ✅ met · ✖ dropped.

| # | The plug-in must | From | Added | Status |
|---|---|---|---|---|
| Q-01 | Register one method under the entry point group `qtwin.calibration`, with the public name `company` | C-04, D-B-3 | 2026-12-10 | ⬜ |
| Q-02 | Implement the method interface that C-04 defines (§3, to be filled in) | C-04 | 2026-12-10 | ⬜ |
| Q-03 | Hold the company's module from the internal archive, unchanged, with its own unit tests (the fit and programming tests of the archive's S-2 test file) | N-9 | 2026-12-10 | ⬜ |
| Q-04 | Depend on `q-twin` at a pinned version. `q-twin` never depends on it | A§4 rule 3 | 2026-12-10 | ⬜ |
| Q-05 | Report its own version, so a run can record which version of the method ran | C-08 | 2026-12-10 | ⬜ |
| Q-06 | Carry a test that runs S-2 on a made-up pack with the plug-in installed, and checks that the report names the method and not the ideal fallback | C-10 | 2026-12-10 | ⬜ |
| Q-07 | Have its own private CI and its own licence (all rights reserved; it is outside the public licence) | A§4 | 2026-12-10 | ⬜ |
| Q-08 | Be installed by the image build of the hosted service, which lives with the deployment and not in `q-twin` | W-03, N-5 | 2026-12-10 | ⬜ |
| Q-09 | Use the import package name `qtwin_calibration`. The engine's import rules forbid that name in `q-twin`, so the plug-in can only be reached through the entry point | R-07 | 2026-12-10 | ⬜ |

Not a need of the plug-in, but tied to it: packs in the internal archive that name the method by its internal id are changed to the public name when they are entered into the company's workspace (N-10).

---

## 5. Open points

| # | Open point | Decides | Status |
|---|---|---|---|
| O-1 | The forward model sits in the company's module today, and the public studies need it to simulate a chip even with ideal calibration. Is it plain physics that can be public, or part of the closed method? | D-B-7 on the board; blocks C-04 and C-10 | ⬜ |
| O-2 | Does the hosted engine install the plug-in at launch? | D-V2-2, N-5 | ⬜ |
| O-3 | The public name `company` | D-B-3 | ⬜ |

---

## 6. Creating the repository, at the end

1. Create the private repository `q-twin-calibration`.
2. Copy the company's module and its tests from the internal archive (Q-03).
3. Add the entry point and the interface (Q-01, Q-02), and the version (Q-05).
4. Pin `q-twin` (Q-04) and add the S-2 test (Q-06) and CI (Q-07).
5. If N-5 says yes, install it in the hosted image (Q-08).

---

## 7. Change log

| Version | Date | Change |
|---|---|---|
| 0.0.1 | 2026-12-10 | First version: the line between public and private, what the studies call today, eight needs, three open points |
| 0.0.1 | 2026-12-10 | (also) Q-09 added from R-07: the import package name |
