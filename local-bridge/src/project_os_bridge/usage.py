"""Local TUI only. Attribute live processes inside the reviewed systemd unit."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time
from typing import NamedTuple

from .core import Jobs
from .diagnostics import bounded_text
from .lifecycle import UNIT, prepared_unit, systemctl


class Process(NamedTuple):
    parent: int
    start: int
    ticks: int
    pages: int


def _service(root):
    unit = prepared_unit(root)
    result = systemctl("show", UNIT, "-p", "FragmentPath", "-p", "ControlGroup", "-p", "MainPID", timeout=1)
    result.check_returncode()
    fields = dict(line.split("=", 1) for line in result.stdout.splitlines())
    group = Path(fields["ControlGroup"])
    pid = int(fields["MainPID"])
    if (pid <= 1 or Path(fields["FragmentPath"]).resolve() != unit or not group.is_absolute()
            or group.name != UNIT or ".." in group.parts):
        raise ValueError("Service not observed")
    return pid, Path("/sys/fs/cgroup") / group.relative_to("/") / "cgroup.procs"


def _owners(queue):
    boot = bounded_text(Path("/proc/sys/kernel/random/boot_id"), 64).strip()
    with queue.transaction(write=False, timeout=0.05) as conn:
        rows = conn.execute("SELECT process FROM jobs WHERE state='RUNNING' OR cleanup='unconfirmed'").fetchall()
    owners = {}
    for row in rows:
        if not row[0]:
            raise ValueError("Owner not attached")
        saved = json.loads(row[0])
        if saved["boot"] != boot:
            raise ValueError("Owner from another boot")
        owners[saved["pid"]] = saved["start"]
    return owners


def _process(pid):
    # stat includes a free-form comm in parentheses. Only numeric fields leave here.
    fields = bounded_text(Path("/proc") / str(pid) / "stat", 65536).rsplit(")", 1)[1].split()
    return Process(int(fields[1]), int(fields[19]), int(fields[11]) + int(fields[12]), int(fields[21]))


def _groups(processes, supervisor, owners):
    if supervisor not in processes or supervisor in owners:
        raise ValueError("Missing supervisor")
    for pid, start in owners.items():
        if processes[pid].start != start:
            raise ValueError("Owner changed")
    groups = {"bridge": {}, "jobs": {}}
    for pid, process in processes.items():
        current = pid
        seen = set()
        while current != supervisor and current not in owners:
            if current in seen:
                raise ValueError("Unstable process tree")
            seen.add(current)
            current = processes[current].parent
        group = "jobs" if current in owners else "bridge"
        groups[group][pid, process.start] = process
    return groups


def _sample(queue, supervisor, members):
    owners = _owners(queue)
    pids = {int(value) for value in bounded_text(members, 65536).split()}
    processes = {pid: _process(pid) for pid in pids}
    if owners != _owners(queue):
        raise ValueError("Jobs changed during observation")
    return time.monotonic(), _groups(processes, supervisor, owners)


def _usage(before, after, seconds):
    # A new PID or a different start time invalidates the delta for that group.
    cpu = None
    if before.keys() == after.keys():
        ticks = sum(process.ticks - before[key].ticks for key, process in after.items())
        if ticks >= 0 and seconds > 0:
            cpu = round(100 * ticks / os.sysconf("SC_CLK_TCK") / seconds, 1)
    pages = sum(process.pages for process in after.values())
    return {"cpu_percent": cpu, "rss_mib": round(pages * os.sysconf("SC_PAGE_SIZE") / 1048576, 1)}


def service_usage(root):
    """No database transaction is held between samples or during procfs reads."""
    try:
        supervisor, members = _service(root)
        queue = Jobs(root / "state", read_only=True)
        start, before = _sample(queue, supervisor, members)
        time.sleep(0.5)
        end, after = _sample(queue, supervisor, members)
        return {key: _usage(before[key], after[key], end - start) for key in after}
    except (OSError, ValueError, TypeError, KeyError, IndexError, RuntimeError,
            sqlite3.Error, subprocess.SubprocessError):
        return None
