"""Medidor ligero de CPU (sistema y grupo de procesos del grabador) vía /proc."""
import os


def _sys_ticks():
    try:
        with open("/proc/stat") as f:
            p = f.readline().split()[1:]
        v = [int(x) for x in p]
        idle = v[3] + (v[4] if len(v) > 4 else 0)
        return sum(v), idle
    except (OSError, ValueError, IndexError):
        return 0, 0


def _group_ticks(pgid):
    """utime+stime acumulado de todos los procesos del grupo `pgid`."""
    total = 0
    try:
        pids = [d for d in os.listdir("/proc") if d.isdigit()]
    except OSError:
        return 0
    for d in pids:
        try:
            with open(f"/proc/{d}/stat") as f:
                s = f.read()
            rest = s[s.rindex(")") + 2:].split()   # tras "(comm) "
            if int(rest[2]) == pgid:                # campo 5: pgrp
                total += int(rest[11]) + int(rest[12])
        except (OSError, ValueError, IndexError):
            continue
    return total


class CpuMeter:
    """sample() → (cpu_sistema_%, cpu_grabador_% de un núcleo). Llamar a intervalos."""

    def __init__(self):
        self._t, self._i = _sys_ticks()
        self._g = None
        self._ncpu = os.cpu_count() or 1

    def sample(self, pgid=None):
        t, i = _sys_ticks()
        dt, di = t - self._t, i - self._i
        self._t, self._i = t, i
        sys_pct = 100.0 * (dt - di) / dt if dt > 0 else 0.0
        rec_pct = None
        if pgid:
            g = _group_ticks(pgid)
            if self._g is not None and dt > 0:
                # dt son ticks de TODOS los núcleos → ×ncpu = ticks de un núcleo
                rec_pct = 100.0 * (g - self._g) * self._ncpu / dt
            self._g = g
        else:
            self._g = None
        return max(0.0, min(100.0, sys_pct)), rec_pct
