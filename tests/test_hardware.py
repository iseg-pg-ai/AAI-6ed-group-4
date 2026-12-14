"""Offline unit and property-based tests for src.core.hardware."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from hypothesis import given
from hypothesis import strategies as st

import src.core.hardware as hw
from src.core.hardware import HardwareProfile, format_bytes_gib, probe_hardware, recommend_quant

_GIB = 1024**3
_QUANT_RANK = {"UD-Q3_K_XL": 1, "UD-Q4_K_XL": 2, "UD-Q6_K_XL": 3, "UD-Q8_K_XL": 4}


def test_recommend_quant_ladder_and_warnings() -> None:
    """recommend_quant selects the highest fitting quant and attaches provenance/container warnings."""
    gpu_16g = recommend_quant(HardwareProfile(os_name="Linux", gpu_name="RX 9070 XT", vram_bytes=16 * _GIB))
    assert gpu_16g.quant == "UD-Q8_K_XL"
    assert gpu_16g.recommended_ngl == 99
    assert gpu_16g.matches_pilot_provenance is True
    assert gpu_16g.warnings == ()

    apple_16g = recommend_quant(
        HardwareProfile(
            os_name="Darwin",
            gpu_name="Apple M3",
            ram_bytes=16 * _GIB,
            vram_bytes=int(16 * _GIB * 0.70),
            is_unified_memory=True,
        )
    )
    assert apple_16g.quant == "UD-Q8_K_XL"
    assert apple_16g.recommended_ngl == 99

    gpu_10g = recommend_quant(HardwareProfile(os_name="Linux", gpu_name="RTX 3080", vram_bytes=10 * _GIB))
    assert gpu_10g.quant == "UD-Q6_K_XL"
    assert gpu_10g.matches_pilot_provenance is False
    assert any("UD-Q8_K_XL" in w for w in gpu_10g.warnings)

    gpu_8g = recommend_quant(HardwareProfile(os_name="Windows", gpu_name="RTX 4060", vram_bytes=8 * _GIB))
    assert gpu_8g.quant == "UD-Q4_K_XL"
    assert gpu_8g.recommended_ngl == 99

    gpu_6g = recommend_quant(HardwareProfile(os_name="Linux", gpu_name="RTX 3060", vram_bytes=6 * _GIB))
    assert gpu_6g.quant == "UD-Q3_K_XL"
    assert gpu_6g.recommended_ngl == 99

    cpu_16g = recommend_quant(HardwareProfile(os_name="Linux", ram_bytes=16 * _GIB))
    assert cpu_16g.quant == "UD-Q4_K_XL"
    assert cpu_16g.recommended_ngl == 0

    low_ram = recommend_quant(HardwareProfile(os_name="Linux", ram_bytes=8 * _GIB, in_container=True))
    assert low_ram.quant == "UD-Q3_K_XL"
    assert low_ram.recommended_ngl == 0
    assert any("container" in w.lower() for w in low_ram.warnings)
    assert any("Google AI Studio" in w for w in low_ram.warnings)

    # Larger context scales only KV-cache headroom, not total model weights
    gpu_16g_16k = recommend_quant(
        HardwareProfile(os_name="Linux", gpu_name="RX 9070 XT", vram_bytes=16 * _GIB),
        ctx=16384,
    )
    assert gpu_16g_16k.quant == "UD-Q8_K_XL"


@given(
    vram_a=st.integers(min_value=0, max_value=64 * _GIB),
    vram_b=st.integers(min_value=0, max_value=64 * _GIB),
)
def test_recommend_quant_monotonic_in_vram(vram_a: int, vram_b: int) -> None:
    """Higher VRAM never reduces GPU offload and never lowers quant quality within the same device tier."""
    low, high = sorted((vram_a, vram_b))
    rec_low = recommend_quant(HardwareProfile(os_name="Linux", ram_bytes=16 * _GIB, vram_bytes=low))
    rec_high = recommend_quant(HardwareProfile(os_name="Linux", ram_bytes=16 * _GIB, vram_bytes=high))
    assert rec_high.recommended_ngl >= rec_low.recommended_ngl
    if rec_low.recommended_ngl == rec_high.recommended_ngl:
        assert _QUANT_RANK[rec_high.quant] >= _QUANT_RANK[rec_low.quant]


def test_probe_hardware_and_formatting_mocked(monkeypatch: pytest.MonkeyPatch) -> None:
    """probe_hardware dispatches cleanly across OSes without real GPU dependencies."""
    assert format_bytes_gib(None) == "unknown"
    assert format_bytes_gib(16 * _GIB) == "16.0 GiB"

    monkeypatch.setattr(hw.platform, "system", lambda: "Linux")
    monkeypatch.setattr(hw, "_detect_container", lambda: False)
    monkeypatch.setattr(hw, "_probe_linux_ram", lambda: 32 * _GIB)
    monkeypatch.setattr(hw, "_probe_nvidia_smi", lambda: (None, None))
    monkeypatch.setattr(hw, "_probe_linux_amd_vram", lambda: ("AMD GPU (card1)", 16 * _GIB))
    linux_prof = probe_hardware()
    assert linux_prof.gpu_name == "AMD GPU (card1)"
    assert linux_prof.vram_bytes == 16 * _GIB
    assert linux_prof.ram_bytes == 32 * _GIB

    def _fake_sysctl(key: str) -> str:
        return str(16 * _GIB) if key == "hw.memsize" else "Apple M3 Pro"

    monkeypatch.setattr(hw.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(hw, "_run_sysctl", _fake_sysctl)
    mac_prof = probe_hardware()
    assert mac_prof.is_unified_memory is True
    assert mac_prof.vram_bytes == int(16 * _GIB * 0.70)


def test_probe_nvidia_smi_parses_largest_gpu(monkeypatch: pytest.MonkeyPatch) -> None:
    """_probe_nvidia_smi parses CSV output from nvidia-smi and picks the largest GPU."""

    def _fake_which(_name: str) -> str:
        return "/usr/bin/nvidia-smi"

    def _fake_run(*_args: object, **_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(returncode=0, stdout="NVIDIA RTX 3060, 12288\nNVIDIA RTX 4090, 24564\n")

    monkeypatch.setattr(hw.shutil, "which", _fake_which)
    monkeypatch.setattr(hw.subprocess, "run", _fake_run)
    nv_name, nv_vram = hw._probe_nvidia_smi()  # pyright: ignore[reportPrivateUsage]
    assert nv_name == "NVIDIA RTX 4090"
    assert nv_vram == 24564 * 1024**2


def test_probe_linux_files_and_error_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Linux sysfs/meminfo and subprocess error paths behave cleanly."""
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       16384000 kB\nMemFree:         8000000 kB\n", encoding="utf-8")
    drm_dir = tmp_path / "drm"
    vram_file = drm_dir / "card1" / "device" / "mem_info_vram_total"
    vram_file.parent.mkdir(parents=True)
    vram_file.write_text(str(16 * _GIB), encoding="utf-8")

    orig_path = hw.Path

    def _redirect_path(p: str | Path) -> Path:
        s = str(p)
        if s == "/proc/meminfo":
            return meminfo
        if s == "/sys/class/drm":
            return drm_dir
        return orig_path(p)

    monkeypatch.setattr(hw, "Path", _redirect_path)
    assert hw._probe_linux_ram() == 16384000 * 1024  # pyright: ignore[reportPrivateUsage]
    assert hw._probe_linux_amd_vram() == ("AMD GPU (card1)", 16 * _GIB)  # pyright: ignore[reportPrivateUsage]

    def _which_none(_name: str) -> None:
        return None

    monkeypatch.setattr(hw.shutil, "which", _which_none)
    assert hw._probe_nvidia_smi() == (None, None)  # pyright: ignore[reportPrivateUsage]
    assert hw._run_sysctl("hw.memsize") is None  # pyright: ignore[reportPrivateUsage]
