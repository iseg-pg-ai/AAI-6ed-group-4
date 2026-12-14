"""Cross-platform hardware probing and GGUF quantization recommendation.

Probes local system RAM and GPU VRAM using read-only standard-library / OS facilities
(no third-party packages) and recommends the best Gemma 4 E4B quantization without
silently altering evaluation provenance.

Ref: Docs/implementation_plan.md, section 5, WP-02.
"""

from __future__ import annotations

import ctypes
import logging
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)

_GIB: Final[int] = 1024**3
_MIB: Final[int] = 1024**2
_PROBE_TIMEOUT_S: Final[float] = 3.0
PILOT_PROVENANCE_QUANT: Final[str] = "UD-Q8_K_XL"

# Minimum allocatable VRAM thresholds for full GPU offload (LLAMA_NGL=99) at ctx=8192
# (weights + ~2.2 GiB KV cache / compute buffer headroom).
_VRAM_LADDER: Final[tuple[tuple[int, str], ...]] = (
    (11 * _GIB, "UD-Q8_K_XL"),
    (int(9.2 * _GIB), "UD-Q6_K_XL"),
    (int(6.8 * _GIB), "UD-Q4_K_XL"),
    (int(5.8 * _GIB), "UD-Q3_K_XL"),
)
_CPU_RAM_THRESHOLD_BYTES: Final[int] = 12 * _GIB


class HardwareProfile(BaseModel):
    """Detected host memory and accelerator capabilities."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    os_name: str
    gpu_name: str | None = None
    vram_bytes: int | None = Field(default=None, ge=0)
    ram_bytes: int | None = Field(default=None, ge=0)
    is_unified_memory: bool = False
    in_container: bool = False


class QuantRecommendation(BaseModel):
    """Deterministic quantization and GPU-offload recommendation."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    quant: str
    recommended_ngl: int = Field(ge=0)
    matches_pilot_provenance: bool
    reason: str
    warnings: tuple[str, ...] = ()


def _detect_container() -> bool:
    """Return True when running inside a Docker/OCI container."""
    return Path("/.dockerenv").exists() or Path("/run/.containerenv").exists()


def _probe_linux_amd_vram() -> tuple[str | None, int | None]:
    """Read discrete AMD GPU VRAM from Linux DRM sysfs without external tools."""
    drm_dir = Path("/sys/class/drm")
    if not drm_dir.is_dir():
        return None, None
    best_vram = 0
    best_name: str | None = None
    for vram_file in sorted(drm_dir.glob("card*/device/mem_info_vram_total")):
        try:
            raw = vram_file.read_text(encoding="utf-8").strip()
            vram = int(raw)
        except (OSError, ValueError):
            continue
        if vram > best_vram:
            best_vram = vram
            best_name = f"AMD GPU ({vram_file.parents[1].name})"
    return (best_name, best_vram) if best_vram > 0 else (None, None)


def _probe_nvidia_smi() -> tuple[str | None, int | None]:
    """Query NVIDIA GPU name and total VRAM via nvidia-smi when available."""
    binary = shutil.which("nvidia-smi")
    if binary is None:
        return None, None
    try:
        proc = subprocess.run(
            [binary, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("nvidia-smi probe failed: %s", exc)
        return None, None
    if proc.returncode != 0:
        return None, None

    best_name: str | None = None
    best_vram = 0
    for line in proc.stdout.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) != 2:
            continue
        try:
            mib = int(parts[1])
        except ValueError:
            continue
        vram = mib * _MIB
        if vram > best_vram:
            best_vram = vram
            best_name = parts[0] or "NVIDIA GPU"
    return (best_name, best_vram) if best_vram > 0 else (None, None)


def _probe_linux_ram() -> int | None:
    """Read MemTotal from /proc/meminfo on Linux."""
    meminfo = Path("/proc/meminfo")
    if not meminfo.is_file():
        return None
    try:
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                fields = line.split()
                if len(fields) >= 2:
                    return int(fields[1]) * 1024
    except (OSError, ValueError):
        return None
    return None


def _probe_windows_ram() -> int | None:
    """Query physical RAM on Windows using kernel32 GlobalMemoryStatusEx."""
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None

    class _MemoryStatusEx(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = _MemoryStatusEx()
    status.dwLength = ctypes.sizeof(_MemoryStatusEx)
    try:
        if windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) == 0:
            return None
        return int(status.ullTotalPhys)
    except (AttributeError, OSError):
        return None


def _run_sysctl(key: str) -> str | None:
    """Read a single sysctl value on macOS with a strict timeout."""
    sysctl_bin = shutil.which("sysctl")
    if sysctl_bin is None:
        return None
    try:
        proc = subprocess.run(
            [sysctl_bin, "-n", key],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def probe_hardware() -> HardwareProfile:
    """Probe the current host's OS, RAM, GPU VRAM, and container status."""
    os_name = platform.system() or "Unknown"
    in_container = _detect_container()
    ram_bytes: int | None = None
    gpu_name: str | None = None
    vram_bytes: int | None = None
    is_unified_memory = False

    if os_name == "Linux":
        ram_bytes = _probe_linux_ram()
        gpu_name, vram_bytes = _probe_nvidia_smi()
        if vram_bytes is None:
            gpu_name, vram_bytes = _probe_linux_amd_vram()
    elif os_name == "Windows":
        ram_bytes = _probe_windows_ram()
        gpu_name, vram_bytes = _probe_nvidia_smi()
    elif os_name == "Darwin":
        mem_raw = _run_sysctl("hw.memsize")
        if mem_raw is not None:
            try:
                ram_bytes = int(mem_raw)
            except ValueError:
                ram_bytes = None
        brand = _run_sysctl("machdep.cpu.brand_string") or ""
        if "apple" in brand.lower() and ram_bytes is not None:
            is_unified_memory = True
            gpu_name = brand
            vram_bytes = int(ram_bytes * 0.70)

    return HardwareProfile(
        os_name=os_name,
        gpu_name=gpu_name,
        vram_bytes=vram_bytes,
        ram_bytes=ram_bytes,
        is_unified_memory=is_unified_memory,
        in_container=in_container,
    )


def format_bytes_gib(num_bytes: int | None) -> str:
    """Format a byte count in GiB for human-readable diagnostics."""
    if num_bytes is None:
        return "unknown"
    return f"{num_bytes / _GIB:.1f} GiB"


def recommend_quant(profile: HardwareProfile, *, ctx: int = 8192) -> QuantRecommendation:
    """Recommend the highest-quality Gemma 4 E4B quant that fits the detected hardware."""
    warnings: list[str] = []
    if profile.in_container:
        warnings.append(
            "Running inside a container: host GPU VRAM is not visible here. "
            "Run this check on the host running llama-server or set LLAMA_MODEL_PATH manually."
        )

    kv_extra = int(max(0.0, (ctx - 8192) / 8192.0) * 1.5 * _GIB)
    vram = profile.vram_bytes
    if vram is not None:
        for min_vram, quant in _VRAM_LADDER:
            required = min_vram + kv_extra
            if vram >= required:
                if quant != PILOT_PROVENANCE_QUANT:
                    warnings.append(
                        f"Selected '{quant}' differs from the official '{PILOT_PROVENANCE_QUANT}' pilot "
                        "provenance; do not mix shards across quantizations."
                    )
                mem_kind = "unified Metal memory" if profile.is_unified_memory else "VRAM"
                return QuantRecommendation(
                    quant=quant,
                    recommended_ngl=99,
                    matches_pilot_provenance=(quant == PILOT_PROVENANCE_QUANT),
                    reason=(
                        f"Detected {profile.gpu_name or 'GPU'} with {format_bytes_gib(vram)} {mem_kind} "
                        f"(>= {format_bytes_gib(required)} needed at ctx={ctx})."
                    ),
                    warnings=tuple(warnings),
                )

    ram = profile.ram_bytes
    if ram is not None and ram >= _CPU_RAM_THRESHOLD_BYTES:
        warnings.append(
            "No GPU with >= 5.8 GiB VRAM detected; CPU inference (LLAMA_NGL=0) is slow for sweeps. "
            "Consider Ollama or Google AI Studio (Profile 3 in .env.example)."
        )
        warnings.append(f"Selected 'UD-Q4_K_XL' differs from the official '{PILOT_PROVENANCE_QUANT}' pilot provenance.")
        return QuantRecommendation(
            quant="UD-Q4_K_XL",
            recommended_ngl=0,
            matches_pilot_provenance=False,
            reason=f"CPU-only fallback using {format_bytes_gib(ram)} system RAM.",
            warnings=tuple(warnings),
        )

    warnings.append(
        "Insufficient GPU VRAM and < 12 GiB system RAM detected. Strongly recommend Profile 3 "
        "(Google AI Studio free tier) in .env.example instead of running local GGUF weights."
    )
    warnings.append(f"Selected 'UD-Q3_K_XL' differs from the official '{PILOT_PROVENANCE_QUANT}' pilot provenance.")
    return QuantRecommendation(
        quant="UD-Q3_K_XL",
        recommended_ngl=0,
        matches_pilot_provenance=False,
        reason=f"Constrained host fallback (RAM: {format_bytes_gib(ram)}, VRAM: {format_bytes_gib(vram)}).",
        warnings=tuple(warnings),
    )
