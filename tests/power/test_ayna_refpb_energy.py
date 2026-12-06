"""Independent interval and accounting checks for the parameterized REFpb model.

The electrical values in these tests are deliberately synthetic. Passing them
validates state/energy accounting, not a measured HBM3 refresh coefficient.
"""

import copy

import pytest
import ramulator
import ramulator.power
from tests.controller_scheduling.harness import ControllerUnderTest


def _plugin(coefficient):
    return ramulator.controller_plugin.Ayna(
        power=ramulator.power.ayna_power(refpb_energy_pJ=coefficient)
    )


def _addr(dut, *, pc=0, sid=0, bg=0, bank=0, row=0, col=0):
    return dut.addr_vec(
        Channel=0, PseudoChannel=pc, Sid=sid, BankGroup=bg, Bank=bank, Row=row, Column=col
    )


def _make(coefficient=6400.0, *, refresh_manager=None):
    dram = ramulator.dram.HBM3(
        org_preset="HBM3_16Gb_8hi", timing_preset="HBM3_6400Mbps"
    )
    kwargs = {"controller_plugins": [_plugin(coefficient)]}
    if refresh_manager is not None:
        kwargs["refresh_manager"] = refresh_manager
    dut = ControllerUnderTest.make_hbm34(dram, **kwargs)
    dut.observed_clock = 0
    return dut


def _power(dut):
    plugins = dut.stats()["controller_plugin"]
    plugins = plugins if isinstance(plugins, list) else [plugins]
    return next(p for p in plugins if p["impl"] == "Ayna")


def _tick(dut):
    issued = dut.tick()
    dut.observed_clock += 1
    return issued


def _advance(dut, end):
    assert end >= dut.observed_clock
    while dut.observed_clock < end:
        _tick(dut)


def _queue_refresh(dut, command="REFpb", *, pc=0, bank=0, sid=0, bg=0):
    target = dut.addr_vec(
        Channel=0,
        PseudoChannel=pc,
        Sid=sid if command == "REFpb" else dut.ALL,
        BankGroup=bg if command == "REFpb" else dut.ALL,
        Bank=bank if command == "REFpb" else dut.ALL,
        Row=dut.ALL,
        Column=dut.ALL,
    )
    dut.priority_send(command, target)


def _wait_for_refresh(dut, count):
    for _ in range(10000):
        refs = [c for c in dut.history if c.command in ("REFab", "REFpb")]
        if len(refs) >= count:
            return refs
        _tick(dut)
    raise AssertionError("Queued refresh commands were not issued")


def _completion(dut, command):
    length = int(dut.dram.command_cycles[command.command] * dut.tick_multiplier)
    return command.clk + length - 1


def _banks(dut):
    return dut.org["sid"] * dut.org["bankgroup"] * dut.org["bank"]


def _assert_total(dut):
    [summary] = ramulator.power.summarize({"controller": dut.stats()})
    assert "E_ref_PB" in summary.breakdown_pJ
    # The backend serializes scalar statistics to six decimal places. The
    # absolute tolerance covers the sum of individually rounded components.
    assert summary.energy_pJ == pytest.approx(sum(summary.breakdown_pJ.values()), rel=1e-12, abs=8e-6)
    assert summary.energy_pJ == pytest.approx(sum(summary.domain_energy_pJ), rel=1e-12, abs=2e-6)
    assert summary.avg_power_mW == pytest.approx(
        summary.energy_pJ / (summary.cycles * dut.timing("tCK_ps")) * 1000,
        rel=1e-12,
        abs=1e-6,
    )


@pytest.mark.parametrize("command", ["REFpb", "REFab"])
@pytest.mark.parametrize("completed", [False, True], ids=["partial", "complete"])
def test_refresh_energy_counts_elapsed_interval_not_future_completion(command, completed):
    dut = _make()
    _advance(dut, 23)
    _queue_refresh(dut, command)
    [ref] = _wait_for_refresh(dut, 1)
    start = _completion(dut, ref)
    duration = dut.timing("nRFCpb" if command == "REFpb" else "nRFC")
    elapsed = duration if completed else duration // 4
    _advance(dut, start + elapsed + (57 if completed else 0))
    p = _power(dut)
    ab = command == "REFab"
    current = p["iDD3N16"] if ab else p["iDD3N1"]
    full_extra = (
        (p["vDD"] * (p["iDD5B"] - p["iDD3N16"]) * 0.001 * duration * dut.timing("tCK_ps"))
        if ab
        else 6400.0
    )
    energy_key = "E_ref_AB" if ab else "E_ref_PB"
    cycles_key = "ref_ab_bank_cycles" if ab else "ref_pb_bank_cycles"
    commands_key = "ref_ab_commands" if ab else "ref_pb_commands"
    assert p[energy_key] == pytest.approx(full_extra * elapsed / duration, rel=1e-12, abs=1e-6)
    assert p[cycles_key] == elapsed * (_banks(dut) if ab else 1)
    assert p[commands_key] == 1
    assert p["unmodelled_commands"] == 0
    assert p["E_bg_act"] == pytest.approx(
        p["vDD"] * current * 0.001 * elapsed * dut.timing("tCK_ps"), rel=1e-12, abs=1e-6
    )
    assert p["E_bg_pre"] == pytest.approx(
        p["vDD"] * p["iDD2N"] * 0.001 * (2 * p["cycles"] - elapsed) * dut.timing("tCK_ps"),
        rel=1e-12,
        abs=1e-6,
    )
    _assert_total(dut)


@pytest.mark.parametrize("command", ["REFpb", "REFab"])
def test_reset_inside_refresh_preserves_remaining_energy(command):
    baseline = _make()
    _queue_refresh(baseline, command)
    [initial] = _wait_for_refresh(baseline, 1)
    duration = baseline.timing("nRFCpb" if command == "REFpb" else "nRFC")
    quarter = duration // 4
    _advance(baseline, _completion(baseline, initial) + quarter)
    before = _power(baseline)

    dut = _make()
    _queue_refresh(dut, command)
    [ref] = _wait_for_refresh(dut, 1)
    start = _completion(dut, ref)
    _advance(dut, start + quarter)
    dut.reset_stats()
    _advance(dut, start + 3 * quarter)
    window = _power(dut)
    key = "E_ref_PB" if command == "REFpb" else "E_ref_AB"
    cycles_key = "ref_pb_bank_cycles" if command == "REFpb" else "ref_ab_bank_cycles"
    assert window[key] == pytest.approx(2 * before[key], rel=1e-12, abs=2e-6)
    assert window[cycles_key] == 2 * quarter * (1 if command == "REFpb" else _banks(dut))
    assert window["cycles"] == 2 * quarter
    assert window["ref_pb_commands"] == window["ref_ab_commands"] == 0
    _assert_total(dut)


def test_overlapping_refreshes_count_each_bank_but_shared_background_once():
    dut = _make(5000.0)
    _queue_refresh(dut, bank=0)
    _queue_refresh(dut, bank=1)
    first, second = _wait_for_refresh(dut, 2)
    a, b = _completion(dut, first), _completion(dut, second)
    duration = dut.timing("nRFCpb")
    assert 0 < b - a < duration
    _advance(dut, b + duration + 30)
    p = _power(dut)
    union = b + duration - a
    overlap = a + duration - b
    delta = (p["iDD3N16"] - p["iDD3N1"]) / (_banks(dut) - 1)
    expected_active = p["vDD"] * 0.001 * dut.timing("tCK_ps") * (
        p["iDD3N1"] * union + delta * overlap
    )
    assert p["E_bg_act"] == pytest.approx(expected_active, rel=1e-12, abs=1e-6)
    assert p["E_bg_pre"] == pytest.approx(
        p["vDD"] * p["iDD2N"] * 0.001 * dut.timing("tCK_ps") * (2 * p["cycles"] - union),
        rel=1e-12,
        abs=1e-6,
    )
    assert p["E_ref_PB"] == pytest.approx(10000.0, rel=1e-12)
    assert p["ref_pb_bank_cycles"] == 2 * duration
    assert p["ref_pb_commands"] == 2
    _assert_total(dut)


def _refresh_with_read_write(coefficient):
    dut = _make(coefficient)
    _queue_refresh(dut, bank=0)
    _queue_refresh(dut, bank=1)
    dut.send_request("Read", _addr(dut, bank=2))
    dut.send_request("Write", _addr(dut, bank=3, col=1))
    first, second = _wait_for_refresh(dut, 2)
    start = _completion(dut, first)
    stop = _completion(dut, second) + dut.timing("nRFCpb")
    _advance(dut, stop + 100)
    assert dut.is_idle()
    columns = [c for c in dut.history if c.command in ("RD", "WR")]
    assert {c.command for c in columns} == {"RD", "WR"}
    assert all(start <= c.clk < stop for c in columns)
    return dut, copy.deepcopy(_power(dut))


def test_coefficient_changes_only_refresh_energy_during_read_write_overlap():
    low, p = _refresh_with_read_write(0.0)
    high, q = _refresh_with_read_write(7000.0)
    assert [(c.clk, c.command, c.addr_vec) for c in low.history] == [
        (c.clk, c.command, c.addr_vec) for c in high.history
    ]
    assert p["E_ref_PB"] == 0
    assert q["E_ref_PB"] == pytest.approx(14000, rel=1e-12)
    assert q["E_total"] - p["E_total"] == pytest.approx(14000, rel=1e-12)
    for key in ("E_bg_act", "E_bg_pre", "E_act", "E_pre", "E_RD", "E_WR", "E_ref_AB"):
        assert q[key] == p[key], key
    assert p["E_RD"] > 0 and p["E_WR"] > 0
    _assert_total(high)


def test_allbank_then_perbank_counts_both_modes_without_leaking_state():
    dut = _make(4400.0)
    _queue_refresh(dut, "REFab")
    _queue_refresh(dut, "REFpb", bank=0)
    first, second = _wait_for_refresh(dut, 2)
    assert second.clk >= first.clk + dut.timing("nRFC")
    _advance(dut, _completion(dut, second) + dut.timing("nRFCpb") + 10)
    p = _power(dut)
    assert p["ref_ab_commands"] == p["ref_pb_commands"] == 1
    assert p["ref_ab_bank_cycles"] == _banks(dut) * dut.timing("nRFC")
    assert p["ref_pb_bank_cycles"] == dut.timing("nRFCpb")
    assert p["E_ref_PB"] == pytest.approx(4400.0, rel=1e-12)
    assert p["E_ref_AB"] > 0 and p["unmodelled_commands"] == 0
    _assert_total(dut)


@pytest.mark.parametrize("coefficient", [-1.0, float("inf"), -float("inf"), float("nan")])
def test_invalid_refresh_coefficient_is_rejected(coefficient):
    with pytest.raises(ValueError, match="refpb_energy_pJ"):
        ramulator.power.ayna_power(refpb_energy_pJ=coefficient)


def test_backend_rejects_invalid_coefficient_when_python_validation_is_bypassed():
    power = ramulator.power.ayna_power()
    power["refpb_energy_pJ"] = -1.0
    with pytest.raises(RuntimeError, match="refpb_energy_pJ"):
        ControllerUnderTest.make_hbm34(
            ramulator.dram.HBM3(org_preset="HBM3_16Gb_8hi", timing_preset="HBM3_6400Mbps"),
            controller_plugins=[ramulator.controller_plugin.Ayna(power=power)],
        )


def test_missing_refresh_coefficient_fails_on_refpb_but_allows_allbank():
    dut = _make(None)
    _queue_refresh(dut, "REFab")
    [ref] = _wait_for_refresh(dut, 1)
    _advance(dut, _completion(dut, ref) + dut.timing("nRFC"))
    assert _power(dut)["E_ref_AB"] > 0
    _queue_refresh(dut, "REFpb", bank=0)
    with pytest.raises(RuntimeError, match="refpb_energy_pJ"):
        for _ in range(100):
            _tick(dut)


def test_power_observer_preserves_per_bank_refresh_scheduling():
    def run(plugins):
        dram = ramulator.dram.HBM3(
            org_preset="HBM3_16Gb_8hi", timing_preset="HBM3_6400Mbps"
        )
        dut = ControllerUnderTest.make_hbm34(
            dram,
            refresh_manager=ramulator.refresh_manager.HBM34PerBankRefresh(),
            controller_plugins=plugins,
        )
        for tick in range(25000):
            if tick in (0, 8000, 16000):
                for bank in range(16):
                    dut.send_request(
                        "Read" if tick != 8000 else "Write",
                        _addr(dut, row=tick // 8000, pc=bank // 8, bg=(bank % 8) // 4, bank=bank % 4),
                    )
            dut.tick()
        assert dut.is_idle()
        assert any(c.command == "REFpb" for c in dut.history)
        return [(c.clk, c.command, c.addr_vec) for c in dut.history]

    assert run([_plugin(3000.0)]) == run([])
