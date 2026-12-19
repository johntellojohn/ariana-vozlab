"""Safe NVIDIA GPU telemetry reader via nvidia-smi."""

from __future__ import annotations

import shutil
import subprocess
from typing import Any


def read_gpu_stats() -> dict[str, Any]:
    if not shutil.which("nvidia-smi"):
        return {"available": False, "gpus": []}

    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=index,name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu,power.draw",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=2.5,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return {"available": False, "gpus": []}

        gpus = []
        for line in proc.stdout.strip().splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 8:
                continue
            mem_total = _safe_float(parts[2])
            mem_used = _safe_float(parts[3])
            mem_free = _safe_float(parts[4])
            gpus.append(
                {
                    "index": int(_safe_float(parts[0])),
                    "name": parts[1],
                    "memory_total_mib": mem_total,
                    "memory_used_mib": mem_used,
                    "memory_free_mib": mem_free,
                    "memory_used_pct": round((mem_used / mem_total * 100.0), 1) if mem_total > 0 else 0.0,
                    "utilization_pct": _safe_float(parts[5]),
                    "temperature_c": _safe_float(parts[6]),
                    "power_draw_w": _safe_float(parts[7]),
                }
            )
        return {"available": len(gpus) > 0, "gpus": gpus}
    except Exception:
        return {"available": False, "gpus": []}


def _safe_float(val: str) -> float:
    try:
        return float(val)
    except Exception:
        return 0.0
