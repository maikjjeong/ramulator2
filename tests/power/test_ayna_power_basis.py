"""Native Ayna sufficient statistics preserve its counters, windows and intervals.

The counts below are independently derived from completion times and interval
unions, including idle pseudo-channels and refresh-active banks. These tests do
not assert electrical calibration of the synthetic REFpb coefficient.
"""

import pytest
import ramulator
import ramulator.power
from tests.controller_scheduling.harness import ControllerUnderTest


EXPOSURES = (
    "basis_pc_active_cycles",
    "basis_pc_precharged_cycles",
    "basis_bank_active_cycles",
    "basis_ref_ab_bank_cycles",
    "basis_ref_pb_bank_cycles",
)
COUNTS = tuple(f"basis_{name}" for name in ("ACT", "PRE", "RD", "WR", "RDA", "WRA"))


def _make():
    dram = ramulator.dram.HBM3(
        org_preset="HBM3_16Gb_8hi", timing_preset="HBM3_6400Mbps"
    )
    return ControllerUnderTest.make_hbm34(
        dram,
        controller_plugins=[
            ramulator.controller_plugin.Ayna(
                power=ramulator.power.ayna_power(refpb_energy_pJ=6400.0)
            )
        ],
    )


def _address(pc=0, sid=0, bank=0):
    return [0, pc, sid, 0, bank, 0, 0]


def _issue(dut, clock, command, address):
    dut.replay_at(clock, [dict(command=command, addr_vec=address)])
    return clock + int(dut.dram.command_cycles.get(command, 1) * dut.tick_multiplier) - 1


def _power(dut, end=None):
    if end is not None:
        dut.replay_at(end, [])
    plugins = dut.snapshot_stats()["controller_plugin"]
    if isinstance(plugins, dict):
        plugins = [plugins]
    return next(p for p in plugins if p["impl"] == "Ayna")


def _check_partition(p):
    assert p["basis_pc_active_cycles"] + p["basis_pc_precharged_cycles"] == (
        p["basis_pc_count"] * p["cycles"]
    )
    assert p["basis_bank_active_cycles"] >= p["basis_pc_active_cycles"]
    assert p["basis_bank_active_cycles"] <= (
        p["basis_pc_active_cycles"] * p["basis_banks_per_pc"]
    )
    assert p["basis_ref_ab_bank_cycles"] == p["ref_ab_bank_cycles"]
    assert p["basis_ref_pb_bank_cycles"] == p["ref_pb_bank_cycles"]


def test_basis_metadata_and_idle_pseudochannels():
    dut = _make()
    p = _power(dut, 37)
    assert p["basis_version"] == 1
    assert p["basis_standard"] == "HBM3"
    assert not p["basis_variation"]
    assert p["basis_start_cycle"] == 0
    assert p["basis_pc_count"] == 2
    assert p["basis_banks_per_pc"] == dut.org["sid"] * dut.org["bankgroup"] * dut.org["bank"]
    assert p["basis_tick_ps"] == dut.timing("tCK_ps")
    for field, timing in (
        ("tRAS", "nRAS"),
        ("tRP", "nRP"),
        ("tBurst", "nBL"),
        ("tRFC", "nRFC"),
        ("tRFCpb", "nRFCpb"),
    ):
        assert p[f"basis_{field}_cycles"] == dut.timing(timing)
    assert p["basis_pc_precharged_cycles"] == 74
    assert p["basis_pc_active_cycles"] == p["basis_bank_active_cycles"] == 0
    assert all(p[key] == 0 for key in COUNTS)
    _check_partition(p)


def test_multiple_sid_banks_and_pseudochannels_use_native_completion_times():
    dut = _make()
    a = _issue(dut, 1, "ACT", _address())
    c = _issue(dut, 21, "ACT", _address(pc=1))
    b = _issue(dut, 100, "ACT", _address(sid=dut.org["sid"] - 1, bank=1))
    _issue(dut, 200, "RD", _address())
    _issue(dut, 300, "WR", _address(pc=1))
    pre_a = _issue(dut, 500, "PREpb", _address())
    pre_b = _issue(dut, 600, "PREab", [0, 0, -1, -1, -1, -1, -1])
    pre_c = _issue(dut, 700, "PREpb", _address(pc=1))
    p = _power(dut, 900)
    assert p["basis_ACT"] == p["basis_PRE"] == 3
    assert p["basis_RD"] == p["basis_WR"] == 1
    assert p["basis_RDA"] == p["basis_WRA"] == 0
    assert p["basis_pc_active_cycles"] == pre_b - a + pre_c - c
    assert p["basis_bank_active_cycles"] == pre_a - a + pre_b - b + pre_c - c
    _check_partition(p)


def test_auto_precharge_basis_tracks_actual_implicit_precharge():
    dut = _make()
    a = _issue(dut, 1, "ACT", _address())
    b = _issue(dut, 21, "ACT", _address(pc=1))
    read = _issue(dut, 100, "RDA", _address())
    write = _issue(dut, 120, "WRA", _address(pc=1))
    p = _power(dut, 122)
    assert p["basis_RDA"] == p["basis_WRA"] == 1
    assert p["basis_RD"] == p["basis_WR"] == p["basis_PRE"] == 0
    pre_read = max(a + dut.timing("nRAS"), read + dut.timing("nCL") + dut.timing("nBL"))
    pre_write = max(
        b + dut.timing("nRAS"),
        write + dut.timing("nBL") + dut.timing("nCWL") + dut.timing("nWR"),
    )
    p = _power(dut, max(pre_read, pre_write) + 1)
    assert p["basis_PRE"] == 2
    assert p["basis_pc_active_cycles"] == p["basis_bank_active_cycles"] == pre_read - a + pre_write - b
    _check_partition(p)


@pytest.mark.parametrize("command", ["REFpb", "REFab"])
def test_reset_during_refresh_and_open_row_differences_the_same_basis_window(command):
    def start(dut):
        _issue(dut, 1, "ACT", _address(pc=1))
        address = _address() if command == "REFpb" else [0, 0, -1, -1, -1, -1, -1]
        return _issue(dut, 21, command, address)

    dut, whole = _make(), _make()
    refresh_start = start(dut)
    assert start(whole) == refresh_start
    duration = dut.timing("nRFCpb" if command == "REFpb" else "nRFC")
    split = refresh_start + duration // 4
    stop = refresh_start + duration + 31
    before = _power(dut, split)
    dut.reset_stats()
    zero = _power(dut)
    assert zero["cycles"] == 0
    assert all(zero[key] == 0 for key in EXPOSURES + COUNTS)
    after = _power(dut, stop)
    total = _power(whole, stop)
    assert after["basis_start_cycle"] == split
    assert after["cycles"] == stop - split
    for key in EXPOSURES + COUNTS:
        assert before[key] + after[key] == total[key], key
    assert all(after[key] == 0 for key in COUNTS)
    banks_refreshed = 1 if command == "REFpb" else total["basis_banks_per_pc"]
    active_row_cycles = stop - int(dut.dram.command_cycles["ACT"] * dut.tick_multiplier)
    assert total["basis_bank_active_cycles"] == active_row_cycles + banks_refreshed * duration
    assert total["basis_pc_active_cycles"] == active_row_cycles + duration
    for p in (before, zero, after, total):
        _check_partition(p)


def test_extra_snapshots_preserve_command_history_and_all_native_statistics():
    observed, uninterrupted = _make(), _make()
    for dut in (observed, uninterrupted):
        _issue(dut, 1, "ACT", _address(pc=1))
        _issue(dut, 21, "REFpb", _address())
        if dut is observed:
            _power(dut, 40)
            _power(dut, 80)
        _issue(dut, 200, "RDA", _address(pc=1))
        if dut is observed:
            _power(dut, 201)
            _power(dut, 500)
    assert _power(observed, 1000) == _power(uninterrupted, 1000)
    assert observed.history == uninterrupted.history
