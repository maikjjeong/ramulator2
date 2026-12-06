# Ayna HBM Power Plugin: Parameterized `REFpb` & Sufficient-Statistics Extension

This fork of [CMU-SAFARI/ramulator2](https://github.com/CMU-SAFARI/ramulator2) extends the built-in **Ayna** HBM power plugin (`src/ramulator/power/ayna.cpp`, `src/ramulator/power/hbm/`) to support **per-bank refresh (`REFpb`)** accounting, **observed-interval refresh energy integration**, and **versioned sufficient-statistics (`basis_*`)** output for exact offline re-evaluation.

---

## 1. Motivation & Summary of Changes

In upstream Ramulator 2.1, the Ayna HBM power plugin models all-bank refresh (`REFab`) via `IDD5B` and treats per-bank refresh (`REFpb`) as an unmodeled command (`unmodelled_commands`). Additionally, upstream `E_ref_AB` charges full `tRFC` energy per issued command even when a measurement window starts or ends mid-refresh.

This fork adds four focused capabilities without altering controller scheduling or upstream DRAM timing semantics:

1. **Explicit Parameterized `REFpb` Energy Model (`refpb_energy_pJ`)**
   - Recognizes `REFpb` as a modeled refresh command (`Role::REFPB`) with bank-level refresh intervals of duration `nRFCpb`.
   - Charges active-like background power during each refreshing bank's `tRFCpb` interval while counting shared pseudo-channel active background power **once** when multiple banks refresh or execute `RD`/`WR` concurrently.
   - Adds an explicit incremental energy term `E_ref_PB` (above active-like background), configured via `ayna_power(refpb_energy_pJ=...)`.
   - **Fail-fast safety**: omitting `refpb_energy_pJ` causes `REFpb` to raise a `RuntimeError` rather than silently reporting zero refresh energy. Setting `refpb_energy_pJ=0.0` explicitly isolates background-only refresh accounting.
   - **Overlap guard**: issuing a second refresh targeting a bank that already has an open refresh interval raises a `RuntimeError`.

2. **Observed-Interval Refresh Integration (`REFab` and `REFpb`)**
   - Tracks separate observed bank-cycle refresh intervals (`refAB`, `refPB`) so both `E_ref_AB` and `E_ref_PB` integrate strictly over elapsed cycles within `[window_start, now]`.
   - Preserves remaining in-flight refresh energy across `reset_stats()` window boundaries without double-counting or dropping partial intervals.

3. **Versioned Sufficient-Statistics Basis (`basis_*`)**
   - Exports the exact cumulative pseudo-channel exposures, bank active cycles, refresh bank-cycles, and command counts consumed by `calcCoreEnergy()` (`basis_version = 1`), enabling exact offline energy re-evaluation and parameter sweeps (when `variation=False`) without re-running full cycle-level simulations.

4. **Deterministic Command Replay Test Support**
   - Extends `ControllerUnderTest` (`tests/utils/test_harness.cpp`, `tests/controller_scheduling/harness.py`) with `replay_at()` and `snapshot_stats()` to validate Ayna interval accounting against exact command sequences.

---

## 2. Usage (Python API)

```python
import ramulator
import ramulator.power

# Pass an explicit incremental REFpb energy coefficient (in pJ per complete REFpb,
# above active-like background) for parameterized sensitivity analysis.
ayna = ramulator.controller_plugin.Ayna(
    power=ramulator.power.ayna_power(refpb_energy_pJ=1000.0)
)

dram = ramulator.dram.HBM3(
    org_preset="HBM3_16Gb_8hi",
    timing_preset="HBM3_6400Mbps",
)
```

`ramulator.power.summarize(stats)` automatically includes `"E_ref_PB"` in `summary.breakdown_pJ` (defaulting to `0.0` for stats dictionaries produced without this field).

### New Ayna Statistics Fields

| Field | Description |
| --- | --- |
| `E_ref_PB` | Incremental per-bank refresh energy (pJ) over observed `REFpb` bank-cycles |
| `refpb_energy_pJ` | Configured incremental energy per complete `REFpb` command (`-1.0` if unset) |
| `ref_pb_commands` / `ref_ab_commands` | `REFpb` and `REFab` commands issued in the measurement window |
| `ref_pb_bank_cycles` / `ref_ab_bank_cycles` | Sum of observed bank-cycles spent in `REFpb` / `REFab` within the window |
| `refresh_model_version` | Refresh accounting schema version (`1`) |
| `basis_*` | Versioned (`basis_version = 1`) sufficient statistics matching `calcCoreEnergy()` (`basis_pc_active_cycles`, `basis_pc_precharged_cycles`, `basis_bank_active_cycles`, `basis_ACT/PRE/RD/WR/RDA/WRA`, `basis_ref_ab_bank_cycles`, `basis_ref_pb_bank_cycles`, and timing/geometry metadata) |

---

## 3. Modeling Assumptions & Scope

Please note the following explicit boundaries when using this extension:

- **No measured HBM3 `REFpb` coefficient is assumed or hardcoded.** Public HBM3 datasheets and upstream Ayna/DRAMPower releases do not provide a direct `IDD5PB` current characterization for `HBM3_16Gb_8hi` / `HBM3_6400Mbps`. The `refpb_energy_pJ` parameter is intended for **explicitly parameterized sensitivity analysis**, not absolute HBM3 hardware power characterization.
- **Uniform power over `tRFCpb`**: incremental `REFpb` energy is integrated uniformly across elapsed cycles of `tRFCpb` (`refpb_energy_pJ * refPB_cycles / tRFCpb`).
- **Additive concurrent banks**: when multiple banks execute `REFpb` simultaneously, incremental `E_ref_PB` adds linearly across banks while shared pseudo-channel active background power is accounted for once via interval union.
- **Unmodeled commands**: `RFMab`, `RFMpb`, power-down, and self-refresh remain unmodeled, matching upstream Ayna.

---

## 4. Building & Running Tests

From the repository root:

```bash
cmake -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j
PYTHONPATH="$PWD/python:$PWD" python3 -m pytest tests/power/ -v
```

Included power test suites:
- `tests/power/test_ayna_model.py` — upstream Ayna tests updated for explicit `refpb_energy_pJ` enforcement and `RFMab`/`RFMpb` unmodeled accounting.
- `tests/power/test_ayna_refpb_energy.py` — partial/complete interval accounting, `reset_stats()` mid-refresh boundaries, overlapping bank refreshes, concurrent `RD`/`WR` overlap invariance, `REFab` + `REFpb` sequencing, invalid coefficient rejection, and scheduling invariance under `HBM34PerBankRefresh`.
- `tests/power/test_ayna_power_basis.py` — exact verification of `basis_*` exposures, multi-SID/multi-PC completion times, implicit auto-precharge (`RDA`/`WRA`), mid-refresh window differencing, and snapshot side-effect freedom.

---

## 5. Attribution & Licenses

- Upstream simulator: [CMU-SAFARI/ramulator2](https://github.com/CMU-SAFARI/ramulator2) (**MIT License**, see [`LICENSE`](../LICENSE)).
- Ayna / DRAMPower HBM power formulas: original **BSD 3-Clause License** and copyright notices are preserved verbatim in [`src/ramulator/power/hbm/LICENSE`](../src/ramulator/power/hbm/LICENSE) and source file headers.
