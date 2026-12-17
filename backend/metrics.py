"""System hardware metrics collector powered by psutil."""

from __future__ import annotations
import os
import platform
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import psutil
psutil.cpu_percent(interval=None)

BYTES_PER_GB = 1024 ** 3


def _default_disk_path() -> str:
    """Return the root filesystem path for the current OS (or DISK_PATH override)."""
    override = os.getenv("DISK_PATH", "").strip()
    if override:
        return override
    return os.path.abspath(os.sep)


def _read_cpu_temp_c() -> float | None:
    """Read SoC/CPU temperature in Celsius (supports Raspberry Pi /sys/class/thermal)."""
    if hasattr(psutil, "sensors_temperatures"):
        try:
            temps = psutil.sensors_temperatures() or {}
            for key in ("cpu_thermal", "soc_thermal", "coretemp", "k10temp", "acpitz"):
                entries = temps.get(key)
                if entries:
                    return round(float(entries[0].current), 1)
            for entries in temps.values():
                if entries:
                    return round(float(entries[0].current), 1)
        except Exception:
            pass

    thermal_file = Path("/sys/class/thermal/thermal_zone0/temp")
    try:
        if thermal_file.exists():
            raw = thermal_file.read_text(encoding="utf-8").strip()
            return round(int(raw) / 1000.0, 1)
    except Exception:
        pass

    return None


def collect_system_metrics() -> dict[str, Any]:
    """Collect current CPU, RAM, Disk, and temperature metrics."""
    cpu_percent = round(psutil.cpu_percent(interval=None), 1)
    logical_cores = psutil.cpu_count(logical=True) or 1
    physical_cores = psutil.cpu_count(logical=False) or logical_cores
    cpu_temp_c = _read_cpu_temp_c()

    vm = psutil.virtual_memory()
    ram_total_gb = round(vm.total / BYTES_PER_GB, 2)
    ram_used_gb = round(vm.used / BYTES_PER_GB, 2)
    ram_percent = round(vm.percent, 1)

    disk_path = _default_disk_path()
    try:
        disk = psutil.disk_usage(disk_path)
    except OSError:
        disk = psutil.disk_usage(os.path.abspath(os.sep))
        disk_path = os.path.abspath(os.sep)

    disk_total_gb = round(disk.total / BYTES_PER_GB, 2)
    disk_used_gb = round(disk.used / BYTES_PER_GB, 2)
    disk_percent = round(disk.percent, 1)

    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "hostname": platform.node(),
        "platform": f"{platform.system()} {platform.release()}",
        "cpu": {
            "percent": cpu_percent,
            "logical_cores": logical_cores,
            "physical_cores": physical_cores,
            "temp_c": cpu_temp_c,
        },
        "ram": {
            "percent": ram_percent,
            "used_gb": ram_used_gb,
            "total_gb": ram_total_gb,
        },
        "disk": {
            "path": disk_path,
            "percent": disk_percent,
            "used_gb": disk_used_gb,
            "total_gb": disk_total_gb,
        },
    }
