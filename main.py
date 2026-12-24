"""Aparejo (was Energia por Jogo): CPU/GPU frequency caps remembered per game.

Armada's power profiles (Armada Control > Power) are global. While a game that has its own entry here runs, its
caps are written over the profile's (scaling_max_freq per CPU policy, GPU devfreq max/min; group wheel can write
them). When the game exits, armada-powerd reloads and puts the active profile back.

Per game, `mode` picks what is automatic: "off" (fixed caps), "gpu" (GpuAuto), "cpu" (CpuAuto) or "both". The CPU
needs an FPS target (`fps_target`); the GPU uses one when set, to check that each step down keeps the frames.
The FPS lock (`limiter`) holds the game at `fps_target` in every mode, fixed clocks included. `cores_off` are CPU
cores turned off while the game runs; with `cores_auto` CoreAuto also turns off the ones whose absence is measured
to save power without costing frames.
"""
import asyncio
import collections
import ctypes
import glob
import hashlib
import io
import json
import mmap
import os
import re
import select
import signal
import statistics
import struct
import subprocess
import threading
import time
import urllib.request
import zipfile

import decky

CPUFREQ = "/sys/devices/system/cpu/cpufreq"
DEVFREQ = "/sys/class/devfreq"
TICK_S = 2.0
MISSING_TICKS = 3
MODES = ("off", "gpu", "cpu", "both")
SETTINGS = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "games.json")
_RX_APPID = re.compile(rb"AppId=(\d+)")
_RX_REAPER = re.compile(rb"\0SteamLaunch\0AppId=(\d+)\0")  # as Steam starts a game, not a command line that only mentions one
_RX_POLICY = re.compile(r"^policy(\d+)$")
_RX_ENGINE = re.compile(rb"drm-engine-gpu:\s*(\d+)")
_RX_CLIENT = re.compile(rb"drm-client-id:\s*(\d+)")
_RX_CYCLES = re.compile(rb"drm-cycles-gpu:\s*(\d+)")
CPU_SYS = "/sys/devices/system/cpu"
POWER = "/sys/class/power_supply"


def raw(path):
    """A file's bytes, without Python's file objects: they cost more than the kernel's part, and the controllers read
    dozens of small files ten times a second."""
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    try:
        data = part = os.read(fd, 65536)
        while part:
            part = os.read(fd, 65536)
            data += part
        return data
    finally:
        os.close(fd)


def read(path, default=""):
    try:
        return raw(path).decode("utf-8", "replace").strip()
    except OSError:
        return default


def write(path, value):
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(str(value))
        return True
    except OSError as exc:
        decky.logger.warning(f"write {path}={value}: {exc}")
        return False


def ints(text):
    out = []
    for item in text.split():
        try:
            out.append(int(item))
        except ValueError:
            pass
    return sorted(set(out))


def at_most(freqs, target):
    below = [f for f in freqs if f <= target]
    return below[-1] if below else freqs[0]


def nearest_index(freqs, value):
    best = 0
    for i, f in enumerate(freqs):
        if f <= value:
            best = i
    return best


def percentile(values, q):
    if not values:
        return 0.0
    s = sorted(values)
    return s[min(len(s) - 1, int(len(s) * q))]


def cpu_policies():
    out = []
    try:
        names = os.listdir(CPUFREQ)
    except OSError:
        return out
    for name in names:
        m = _RX_POLICY.match(name)
        if not m:
            continue
        path = os.path.join(CPUFREQ, name)
        freqs = ints(read(os.path.join(path, "scaling_available_frequencies")))
        if not freqs:
            low, high = read(os.path.join(path, "cpuinfo_min_freq")), read(os.path.join(path, "cpuinfo_max_freq"))
            freqs = ints(f"{low} {high}")
        if not freqs:
            continue
        out.append({
            "id": int(m.group(1)),
            "path": path,
            "cpus": read(os.path.join(path, "related_cpus")),
            "freqs": freqs,
            "max": int(read(os.path.join(path, "scaling_max_freq"), "0") or 0),
        })
    out.sort(key=lambda p: p["id"])
    return out


class Cores:
    """Turns CPU cores off and on (hotplug), always leaving the game MIN_ON cores. Core 0 is never unplugged: the
    system keeps it, and "off" only keeps the game's threads out of it (affinity), so a game can be left with nothing
    but the big cores. What is off by our hand is written to MARK first, so cores left off by a crash come back when the plugin starts again."""
    MIN_ON = 2
    MARK = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "cores-off")

    def __init__(self):
        self.off = set()
        self.ban = set()   # cores the game's threads are kept out of: everything asked for, once core 0 is in it
        self.had = {}      # thread -> (its start time, the cores it had), only when not all of them
        self.noted = False
        self.unpin = False
        self.procs = tuple  # gives the game's processes
        self.failed = {}  # cpu -> monotonic time the kernel refused it
        left = ints(read(self.MARK))
        if left:
            decky.logger.info(f"cores {left} were left off: turning them on")
            self.off = set(left)
            self.apply(())

    @staticmethod
    def present():
        return parse_cpus(read(os.path.join(CPU_SYS, "present")))

    @staticmethod
    def online():
        return parse_cpus(read(os.path.join(CPU_SYS, "online")))

    @classmethod
    def allowed(cls, off, present=None):
        """The part of `off` that may be turned off."""
        present = cls.present() if present is None else present
        want = sorted({c for c in off if isinstance(c, int) and not isinstance(c, bool) and c in present})
        return want if len(present) - len(want) >= cls.MIN_ON else [c for c in want if c][:max(0, len(present) - cls.MIN_ON)]

    def apply(self, off):
        """Exactly the cores in `off` are off, of those this plugin controls. True when something changed."""
        want = set(self.allowed(off))
        if want and not self.noted:
            self.snapshot()
        before = (self.ban, bool(self.off))
        self.ban = want if 0 in want else set()
        want = want - {0}
        if (before[0] and not self.ban) or (before[1] and not want):
            self.unpin = True
        changed = self.switch(want)
        self.settle()
        return changed

    def switch(self, want):
        now = time.monotonic()
        online = set(self.online())
        down = [c for c in sorted(want & online, reverse=True) if now - self.failed.get(c, -1e9) > 60]
        up = sorted((self.off - want) - online)
        if not down and not up:
            if self.off != want & self.off | (want - online):
                self.off = want - online
                self.mark()
            return False
        self.off |= set(down)
        self.mark()
        for c in up:
            write(os.path.join(CPU_SYS, f"cpu{c}", "online"), 1)
        for c in down:
            if not write(os.path.join(CPU_SYS, f"cpu{c}", "online"), 0):
                self.failed[c] = now
        online = set(self.online())
        self.off = {c for c in self.off if c not in online}
        self.mark()
        CPU_CHANGED[0] = time.monotonic()
        return True

    def snapshot(self):
        """The cores each thread of the game may use, noted before the first one goes off: with a core off the kernel
        leaves it out of the answer, and a thread tied to it (Far Cry 3 ties one to each) loses that tie."""
        present = set(self.present())
        for tid in [t for pid in self.procs() for t in task_ids(pid)]:
            try:
                have = os.sched_getaffinity(tid)
                if have != present:
                    self.had[tid] = (thread_start(tid), have)
            except OSError:
                pass
        self.noted = True

    def settle(self):
        """Keeps the game's threads out of the banned cores; once every core is back each gets its own set again."""
        if not self.noted or not (self.ban or self.unpin):
            return
        present = set(self.present())
        for tid in [t for pid in self.procs() for t in task_ids(pid)]:
            start, base = self.had.get(tid) or (None, present)
            if start is not None and thread_start(tid) != start:
                base = present
            want = (base - self.ban or present - self.ban) if self.ban else base
            try:
                if self.unpin or os.sched_getaffinity(tid) & self.ban:
                    os.sched_setaffinity(tid, want)
            except OSError:
                try:
                    os.sched_setaffinity(tid, present - self.ban)  # none of its own cores is on
                except OSError:
                    pass  # it ended
        self.unpin = False
        if not self.off and not self.ban:
            self.had, self.noted = {}, False

    def mark(self):
        try:
            if self.off:
                os.makedirs(os.path.dirname(self.MARK), exist_ok=True)
                with open(self.MARK, "w", encoding="utf-8") as f:
                    f.write(" ".join(str(c) for c in sorted(self.off)))
            elif os.path.exists(self.MARK):
                os.unlink(self.MARK)
        except OSError as exc:
            decky.logger.warning(f"cores mark: {exc}")


def task_ids(pid):
    try:
        return [int(t) for t in os.listdir(f"/proc/{pid}/task")]
    except OSError:
        return []


def thread_start(tid):
    """Start time of a thread: the same number later may be another one."""
    return read(f"/proc/{tid}/stat").rpartition(")")[2].split()[19:20]


def parse_cpus(text):
    out = []
    for part in text.replace(",", " ").split():
        low, _, high = part.partition("-")
        if low.isdigit() and (high or low).isdigit():
            out.extend(range(int(low), int(high or low) + 1))
    return out


POWER_SLOW = [0.0]  # until when the sensors are left alone


def power_w():
    """Whole-device power in W (from the charger minus what goes into the battery), None without a sensor. Also when it
    hangs: the battery's firmware took 0.6 s for every value once (Odin 3, 2026-12-23), and the clocks waited for it."""
    start = time.monotonic()
    if start < POWER_SLOW[0]:
        return None
    try:
        names = os.listdir(POWER)
    except OSError:
        return None
    total, seen = 0.0, False
    for name in names:
        base = os.path.join(POWER, name)
        i, v = read(os.path.join(base, "current_now")), read(os.path.join(base, "voltage_now"))
        if not i.lstrip("-").isdigit() or not v.isdigit():
            continue
        kind = read(os.path.join(base, "type"))
        if kind == "Battery":
            total -= int(i) * int(v) / 1e12  # current into the battery is positive
        elif read(os.path.join(base, "online"), "1") != "0":
            total += int(i) * int(v) / 1e12
        seen = True
    if time.monotonic() - start > 0.15:
        POWER_SLOW[0] = time.monotonic() + 300
        decky.logger.warning("the power sensor hangs: left alone for 5 minutes")
        return None
    return total if seen else None


class CpuMeter:
    """What the CPU really does, which nothing here measured before 0.3.0 (the CPU was only judged by lost frames).

    Per core: busy share (/proc/stat). Per frequency policy: how long it ran at each clock (time_in_state), so a cap
    the governor never reaches is seen at once. For the game: cores' worth of work, and `crit`, the busy share of its
    heaviest thread counting the time it waited for a core (schedstat: run + run queue wait), which says whether a
    thread is what holds the frame. Threads that did nothing are only looked at every IDLE_S."""
    MIN_S = 0.9
    KEEP_S = 12.0
    IDLE_S = 8.0

    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        self.t = 0.0
        self.stat = {}
        self.busy = {}
        self.tis = {}
        self.res = collections.deque()  # (time, {policy: {khz: share}})
        self.threads = {}  # (pid, tid) -> (run ns, wait ns, time read, idle)
        self.top = []  # (share of a core, tid, pid) of the busiest threads, for WorkMeter
        self.game = collections.deque()  # (time, cores used, crit, wait share)

    @staticmethod
    def read_stat():
        out = {}
        for line in read("/proc/stat").splitlines():
            if line.startswith("cpu") and line[3:4].isdigit():
                f = line.split()
                v = [int(x) for x in f[1:9]]
                out[int(f[0][3:])] = (sum(v), v[3] + v[4])
        return out

    def update(self, pids=()):
        with self.lock:
            now = time.monotonic()
            dt = now - self.t
            if dt < self.MIN_S:
                return
            stale = dt > 10
            self.t = now
            stat = self.read_stat()
            self.busy = {c: 1 - (idle - self.stat[c][1]) / (total - self.stat[c][0])
                         for c, (total, idle) in stat.items() if c in self.stat and total > self.stat[c][0]}
            self.stat = stat
            self.residency(now, stale)
            self.scan(now, dt, stale, pids)

    def residency(self, now, stale):
        shares = {}
        try:
            names = [n for n in os.listdir(CPUFREQ) if _RX_POLICY.match(n)]
        except OSError:
            names = []
        for name in names:
            cur = {}
            for line in read(os.path.join(CPUFREQ, name, "stats", "time_in_state")).splitlines():
                f = line.split()
                if len(f) == 2:
                    cur[int(f[0])] = int(f[1])
            old = self.tis.get(name)
            self.tis[name] = cur
            if not old or stale:
                continue
            d = {k: v - old.get(k, 0) for k, v in cur.items() if v > old.get(k, 0)}
            if d:
                shares[int(name[6:])] = d
        self.res.append((now, shares))
        while now - self.res[0][0] > self.KEEP_S:
            self.res.popleft()

    def scan(self, now, dt, stale, pids):
        run_all = wait_all = 0
        crit = 0.0
        threads = {}
        top = []
        for pid in pids:
            try:
                tids = os.listdir(f"/proc/{pid}/task")
            except OSError:
                continue
            for tid in tids:
                key = (pid, tid)
                old = self.threads.get(key)
                if old and old[3] >= 2 and now - old[2] < self.IDLE_S:
                    threads[key] = old
                    continue
                try:
                    run, wait = map(int, raw(f"/proc/{pid}/task/{tid}/schedstat").split()[:2])
                except (OSError, ValueError):
                    continue
                if old and not stale:
                    span = (now - old[2]) * 1e9
                    d_run, d_wait = run - old[0], wait - old[1]
                    run_all += d_run / span
                    wait_all += d_wait / span
                    crit = max(crit, min((d_run + d_wait) / span, 1.0))
                    if d_run > span * 0.03:
                        top.append((d_run / span, int(tid), pid))
                    threads[key] = (run, wait, now, old[3] + 1 if d_run < span * 0.002 else 0)
                else:
                    threads[key] = (run, wait, now, 0)
        known = bool(self.threads) and not stale
        self.threads = threads
        self.top = sorted(top, reverse=True)[:12]
        if known and threads:
            self.game.append((now, run_all, crit, wait_all / run_all if run_all else 0.0))
        while self.game and now - self.game[0][0] > self.KEEP_S:
            self.game.popleft()

    def _mean(self, i, seconds):
        now = time.monotonic()
        with self.lock:
            v = [g[i] for g in self.game if now - g[0] <= seconds]
        return sum(v) / len(v) if v else None

    def used(self, seconds=5.0):
        """How many cores' worth of CPU time the game takes, None before it is known."""
        return self._mean(1, seconds)

    def crit(self, seconds=5.0):
        return self._mean(2, seconds)

    def level(self, policy, q=0.9, seconds=8.0):
        """The clock (kHz) this policy stayed at or under for share `q` of the time, None before it is known."""
        now = time.monotonic()
        total = collections.Counter()
        with self.lock:
            for t, shares in self.res:
                if now - t <= seconds:
                    total.update(shares.get(policy, {}))
        n, acc = sum(total.values()), 0
        for khz in sorted(total):
            acc += total[khz]
            if acc >= n * q:
                return khz
        return None

    def at_cap(self, policy, cap, seconds=4.0):
        """Share of the time this policy ran at its cap (it wanted more, or just enough)."""
        now = time.monotonic()
        hit = n = 0
        with self.lock:
            for t, shares in self.res:
                if now - t <= seconds:
                    for khz, v in shares.get(policy, {}).items():
                        n += v
                        hit += v if khz >= cap else 0
        return hit / n if n else None


def perf_open(kind, config, tid, group=-1, period=0, kernel=True):
    """perf_event_open, which libc does not wrap, for one thread. With a `period` (ns) the kernel leaves a note every
    so much CPU time: when (on time.monotonic()'s clock), on which core, and the counts of the whole group."""
    number = {"aarch64": 241, "x86_64": 298}.get(os.uname().machine)
    if number is None:
        raise OSError("no perf_event_open here")
    flags = 1 << 6 | 1 << 25 | (0 if kernel else 1 << 5)  # without the hypervisor, own clock, without the kernel
    attr = struct.pack("<IIQQQQQIIQQQQIiQIHH", kind, 112, config, period, 4 | 16 | 128 if period else 0, 8, flags,
                       0, 0, 0, 0, 0, 0, 0, time.CLOCK_MONOTONIC, 0, 0, 0, 0)
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.syscall(ctypes.c_long(number), ctypes.create_string_buffer(attr, 112), ctypes.c_long(tid),
                      ctypes.c_long(-1), ctypes.c_long(group), ctypes.c_long(8))
    if fd < 0:
        raise OSError(ctypes.get_errno(), "perf_event_open: " + os.strerror(ctypes.get_errno()))
    return fd


def perf_sources():
    """What selects the counters: one entry, or one per kind of core on chips where each kind counts apart (then a
    general event would count on one kind only and read 0 on the others)."""
    base = "/sys/bus/event_source/devices"
    try:
        names = [n for n in sorted(os.listdir(base)) if n.startswith("armv") and os.path.exists(f"{base}/{n}/cpus")]
    except OSError:
        names = []
    kinds = [read(f"{base}/{n}/type") for n in names]
    return [int(k) << 32 for k in kinds if k.isdigit()] if len(kinds) > 1 else [0]


class ThreadWork:
    """One thread of the game, as WorkMeter follows it."""
    NOTE = struct.Struct("<IHHQIIQQQQ")  # type, -, size, time, core, -, how many counts, CPU time, cycles, refills
    PAGES = 16   # of notes: over a second of a thread that never rests
    KEEP_S = 2.2
    NOTES_S = 1.5

    def __init__(self, tid, pid, sources, kernel=True):
        self.tid, self.pid = tid, pid
        self.rings = []  # [files, memory shared with the kernel, last counts], one per entry of perf_sources()
        self.notes = collections.deque()  # (end ms, ms of CPU, speed x ms of work)
        self.steps = collections.deque()  # (from, to, ms working, ms waiting in a loop, ms queued, speed x ms, {policy: ms})
        self.bins = {}  # number of a stretch as long as a frame -> speed x ms of work in it
        self.goal = 0.0
        self.asks = collections.deque()  # (time, the speed it needed)
        self.sched = None
        self.seen = self.real = 0.0  # ms of CPU in the notes, and by the scheduler's own count
        self.home = None     # the policy it runs on
        self.allowed = frozenset()
        self.listed = 0.0    # last time it was among the busiest
        self.full_since = None  # it takes all the time it gets since then
        self.full_speed = 0.0
        self.hog = False
        self.needed_until = 0.0  # it was left out as a hog and frames were lost: not before then again
        self.needed_s = 120.0    # twice as long each time
        self.born = time.monotonic()
        self.load = self.mean_load = self.need = self.pace = self.usual = 0.0  # CpuAuto's last figures for it
        self.rush = (0.0, 0.0)  # until when it needs at least which speed
        try:
            for source in sources:
                self.rings.append(self.ring(source, kernel))
            self.allowed = frozenset(os.sched_getaffinity(tid))
        except OSError:
            self.close()
            raise

    def ring(self, source, kernel):
        files = []
        try:
            files.append(perf_open(1, 1, self.tid, -1, int(WorkMeter.SLOT_MS * 1e6), kernel))
            files.append(perf_open(0, source, self.tid, files[0], 0, kernel))  # cycles
            files.append(perf_open(3, source | 0x10000, self.tid, files[0], 0, kernel))  # L1 data cache refills
            return [files, mmap.mmap(files[0], (self.PAGES + 1) * mmap.PAGESIZE), None]
        except (OSError, ValueError) as exc:
            for fd in files:
                os.close(fd)
            raise exc if isinstance(exc, OSError) else OSError(str(exc))

    def close(self):
        for files, shared, _ in self.rings:
            try:
                shared.close()
            except (BufferError, ValueError):
                pass
            for fd in files:
                try:
                    os.close(fd)
                except OSError:
                    pass
        self.rings = []

    def fresh(self, ring):
        """The notes left since the last call, oldest first."""
        shared, page, size = ring[1], mmap.PAGESIZE, self.PAGES * mmap.PAGESIZE
        head, tail = struct.unpack_from("<QQ", shared, 1024)
        if head == tail:
            return []
        a, b = tail % size, head % size
        data = shared[page + a:page + b] if a < b else shared[page + a:page + size] + shared[page:page + b]
        struct.pack_into("<Q", shared, 1032, head)
        note = self.NOTE
        if len(data) % note.size == 0:
            rows = list(note.iter_unpack(data))
            if rows[0][2] == rows[-1][2] == note.size:
                return rows
        rows, at = [], 0
        while at + 8 <= len(data):  # something else in between (notes lost because the memory was full)
            kind, _, length = struct.unpack_from("<IHH", data, at)
            if not length:
                break
            if kind == 9 and length == note.size:
                rows.append(note.unpack_from(data, at))
            at += length
        return rows

    def update(self, now, since, goal, cores):
        """Takes in what the thread did after `since`. False when it ended."""
        sched = read(f"/proc/{self.pid}/task/{self.tid}/schedstat").split()
        if len(sched) < 2:
            return False
        ran, queued = int(sched[0]) / 1e6, int(sched[1]) / 1e6
        late = max(queued - self.sched[1], 0.0) if self.sched else 0.0
        self.real += ran - self.sched[0] if self.sched else 0.0
        self.sched = (ran, queued)
        if abs(goal - self.goal) > 0.5:
            self.goal, self.bins = goal, {}
        work = spin = pace = 0.0
        where = {}
        bins, notes = self.bins, self.notes
        least = WorkMeter.SPIN * 1000
        note = notes.append
        for ring in self.rings:
            rows, last = self.fresh(ring), ring[2]
            if not rows:
                continue
            if last is None:
                last, rows = rows[0][7:], rows[1:]
            clock0, cycles0, refills0 = last
            # hundreds of them a pass: most are on the same core and in the same frame as the one before
            seen, policy, per, there, frame, inside = -1, None, 0.0, 0.0, None, 0.0
            for _, _, _, at, core, _, _, clock, cycles, refills in rows:
                if clock > clock0:
                    ms, end = (clock - clock0) / 1e6, at / 1e6
                    if core != seen:
                        if there:
                            where[policy] = where.get(policy, 0.0) + there
                        seen, there = core, 0.0
                        policy, per = cores.get(core, (None, 0.0))
                    there += ms
                    if refills - refills0 >= least * ms:
                        done = (cycles - cycles0) * per
                        work += ms
                        pace += done
                        k = int(end / goal)
                        if k != frame:
                            if inside:
                                bins[frame] = bins.get(frame, 0.0) + inside
                            frame, inside = k, 0.0
                        inside += done
                        note((end, ms, done))
                    else:
                        spin += ms
                        note((end, ms, 0.0))
                clock0, cycles0, refills0 = clock, cycles, refills
            if there:
                where[policy] = where.get(policy, 0.0) + there
            if inside:
                bins[frame] = bins.get(frame, 0.0) + inside
            ring[2] = (clock0, cycles0, refills0)
        self.seen += work + spin
        self.steps.append((since, now, work, spin, late, pace, where))
        while now - self.steps[0][1] > self.KEEP_S:
            self.steps.popleft()
        old = (now - self.NOTES_S) * 1000
        while notes and notes[0][0] < old:
            notes.popleft()
        first = int((now - self.KEEP_S) * 1000 / goal)
        while bins:
            k = next(iter(bins))
            if k >= first:
                break
            del bins[k]
        if where:
            self.home = max(where, key=where.get)
        return True

    def recent(self, seconds, after=0.0):
        """(share of the time it worked, share it waited for a core, the speed it worked at) over the last `seconds`, one
        look at least, as far as they began after `after`; None when there are none."""
        span = work = queued = pace = 0.0
        for a, b, w, _, q, p, _ in reversed(self.steps):
            if a < after or span and span >= seconds * 950:
                break
            span += (b - a) * 1000
            work += w
            queued += min(q, (b - a) * 300)
            pace += p
        if span <= 0:
            return None
        work_share = min(work / span, 1.0)
        return work_share, min(queued / span, 1.0 - work_share), pace / work if work else 0.0

    def heavy(self, now, after=0.0, q=0.05):
        """The speed that one frame in twenty of the last 2 s needs to do its work in one frame's time."""
        first = int(max(now - 2.0, after) * 1000 / self.goal) + 1
        count = int(now * 1000 / self.goal) - first
        if count < 10:
            return 0.0
        done = sorted((v for k, v in self.bins.items() if k >= first), reverse=True)
        rank = int(count * q)
        return done[rank] / self.goal if rank < len(done) else 0.0

    def share(self, a, b):
        """How much of the time from `a` to `b` (ms) it spent working."""
        total = 0.0
        for end, ms, work in reversed(self.notes):
            if end <= a:
                break
            if work and end - ms < b:
                total += min(end, b) - max(end - ms, a)
        return total / (b - a)

    def done(self, a, b):
        """The work (speed x ms) it did from `a` to `b` (ms)."""
        total = 0.0
        for end, ms, work in reversed(self.notes):
            if end <= a:
                break
            if work and end - ms < b:
                total += work * (min(end, b) - max(end - ms, a)) / ms
        return total


class WorkMeter:
    """How much the game's busiest threads really do, read ten times a second: what CpuAuto works out the clocks from.

    How busy a thread looks says little, because many games run in circles while they wait for the next frame: Judgment's
    main thread reads 85-94 % at any clock. So every SLOT_MS of a thread's CPU time the kernel notes its cycles and
    its L1 cache refills. A loop that waits goes over the same few bytes (under 0.1 refills per us), real work does not
    (over 1 per us; Judgment, Far Cry 3 and Lies of P, 2026-12-22), with next to nothing in between. The stretches
    without refills are left out, and the cycles of the rest are the clock the thread needs.

    Speeds are in the kernel's capacity units (1024 = the fastest core at its top clock), so that a thread can be
    compared between kinds of cores."""
    SLOT_MS = 1.0
    SPIN = 0.3      # refills per us under which a stretch is a wait
    THREADS = 5
    HOGS = 2        # followed besides those
    SHARE = 0.08    # of a core: a thread under it holds no frame back
    PICK_S = 1.0
    GONE_S = 3.0
    KERNEL = True   # the time in the kernel counts too (needs root)
    checked = None

    def __init__(self, meter, policies):
        self.meter = meter
        self.sources = perf_sources()
        self.cores = {}  # core -> (policy, capacity per kHz)
        self.per = {}
        for p in policies:
            cpus = parse_cpus(p["cpus"])
            capacity = max((int(read(os.path.join(CPU_SYS, f"cpu{c}", "cpu_capacity"), "0") or 0) for c in cpus), default=0)
            self.per[p["id"]] = (capacity or 1024) / p["freqs"][-1]
            for c in cpus:
                self.cores[c] = (p["id"], self.per[p["id"]])
        self.threads = {}
        self.ready = False  # the game's threads are known
        self.t = 0.0
        self.picked = 0.0
        self.error = ""

    @classmethod
    def works(cls):
        """Whether work can be told from waiting here: tried once, on this very thread."""
        if cls.checked is None:
            cls.checked = False
            for kernel in (True, False):
                try:
                    cls.KERNEL = kernel
                    me = ThreadWork(threading.get_native_id(), os.getpid(), perf_sources(), kernel)
                except OSError as exc:
                    decky.logger.warning(f"thread work ({'with' if kernel else 'without'} the kernel): {exc}")
                    continue
                try:
                    block, start, total = bytearray(4 << 20), time.thread_time(), 0
                    while time.thread_time() - start < 0.012:
                        for i in range(0, len(block), 4160):
                            total += block[i]
                    now = time.monotonic()
                    me.update(now, now - 0.02, 16.7, {c: (0, 1.0) for c in range(256)})
                    cls.checked = me.steps[-1][2] > 5 and me.steps[-1][5] > 0
                    decky.logger.info(f"thread work: {me.steps[-1][2]:.0f} ms seen of 12, "
                                      f"{'usable' if cls.checked else 'not usable'}")
                finally:
                    me.close()
                break
        return cls.checked

    def close(self):
        for t in self.threads.values():
            t.close()
        self.threads = {}

    def pick(self, now):
        """Follows the busiest threads; one that takes all it gets (a hog) does not push out the others."""
        self.picked = now
        self.ready = self.ready or bool(self.meter.game)
        room, hogs = self.THREADS, self.HOGS
        for share, tid, pid in self.meter.top:
            t = self.threads.get(tid)
            if share < (self.SHARE if t is None else self.SHARE / 2):
                continue
            hog = t.hog if t is not None else share > 0.97 and room < self.THREADS
            if (hogs if hog else room) <= 0:
                continue
            if t is None:
                try:
                    t = self.threads[tid] = ThreadWork(tid, pid, self.sources, self.KERNEL)
                except OSError as exc:
                    if exc.errno != 3:  # 3: it ended meanwhile
                        self.error = str(exc)
                    continue
            t.listed = now
            try:
                t.allowed = frozenset(os.sched_getaffinity(tid))
            except OSError:
                pass  # it ended: update() sees it
            hogs, room = (hogs - 1, room) if hog else (hogs, room - 1)
        for tid, t in list(self.threads.items()):
            if now - t.listed > self.GONE_S:
                t.close()
                del self.threads[tid]

    def update(self, now, goal_ms):
        """One look at every thread. `goal_ms`: how long a frame may take."""
        since, self.t = self.t, now
        if now - self.picked >= self.PICK_S:
            self.pick(now)
        if not since:
            return
        for tid, t in list(self.threads.items()):
            if not t.update(now, since, goal_ms, self.cores):
                t.close()
                del self.threads[tid]

    def blind(self):
        """The notes miss much of what the scheduler counted: they can't be trusted."""
        seen, real = sum(t.seen for t in self.threads.values()), sum(t.real for t in self.threads.values())
        return real > 3000 and seen < real * 0.6

    def busiest(self, a, b):
        """(share of the time from `a` to `b` (ms) spent working, thread) of the thread that worked the most. No hogs."""
        return max(((t.share(a, b), t) for t in self.threads.values() if not t.hog), key=lambda x: x[0], default=(0.0, None))

    def together(self, a, b):
        """(share of the time from `a` to `b` (ms) in which at least one thread worked, the speed they had). No hogs."""
        spans, total, upto, work, ran = [], 0.0, a, 0.0, 0.0
        for t in self.threads.values():
            if t.hog:
                continue
            for end, ms, done in reversed(t.notes):
                if end <= a:
                    break
                if done and end - ms < b:
                    spans.append((end - ms, min(end, b)))
                    work, ran = work + done, ran + ms
        for start, end in sorted(spans):
            if end > upto:
                total += end - max(start, upto)
                upto = end
        return total / (b - a), work / ran if ran else 0.0


def gpu_device():
    try:
        names = sorted(os.listdir(DEVFREQ))
    except OSError:
        return None
    for name in names:
        if "gpu" not in name and "kgsl" not in name:
            continue
        path = os.path.join(DEVFREQ, name)
        freqs = ints(read(os.path.join(path, "available_frequencies")))
        if freqs:
            return {
                "path": path,
                "freqs": freqs,
                "max": int(read(os.path.join(path, "max_freq"), "0") or 0),
                "min": int(read(os.path.join(path, "min_freq"), "0") or 0),
                "governor": read(os.path.join(path, "governor")),
            }
    return None


CPU_CHANGED = [0.0]  # monotonic time CpuAuto last wrote a CPU cap


def game_mode(cfg):
    """What is automatic for this game. Profiles saved before 0.1.7 have no `mode`: an FPS target meant CPU and
    GPU, `gpu_auto` meant the GPU."""
    if not isinstance(cfg, dict):
        return "off"
    mode = cfg.get("mode")
    if mode in MODES:
        return mode
    if fps_target(cfg):
        return "both"
    return "gpu" if cfg.get("gpu_auto") else "off"


def fps_target(cfg):
    value = cfg.get("fps_target") if isinstance(cfg, dict) else None
    return value if isinstance(value, int) and value > 0 else None


def untouched(cfg):
    """The settings a game gets by itself when it is opened for the first time: nothing in them has been chosen yet, so nothing at all is
    applied, limited or loaded for it. The first choice in the panel makes them settings like any other."""
    return isinstance(cfg, dict) and cfg.get("untouched") is True


def applies(cfg):
    return isinstance(cfg, dict) and cfg.get("enabled", True) is not False and not untouched(cfg)


def manual_off(cfg):
    """The cores the player turned off for this game."""
    off = cfg.get("cores_off") if isinstance(cfg, dict) else None
    return Cores.allowed(off) if isinstance(off, list) else []


class ProcScan:
    """{appid: [reaper pids]}. Steam's reaper keeps "SteamLaunch AppId=<id>" in its command line for the game's
    whole life. A process that is not a reaper is read on two ticks (a fork can still exec into one) and then
    skipped until it exits, so a tick reads a handful of cmdlines instead of every process."""
    CHECKS = 2

    def __init__(self):
        self.others = {}
        self.launched = set()  # the games of the last look that Steam itself started

    def games(self):
        out, launched = {}, set()
        try:
            pids = [p for p in os.listdir("/proc") if p.isdigit()]
        except OSError:
            return out
        others = {}
        for pid in pids:
            seen = self.others.get(pid, 0)
            if seen >= self.CHECKS:
                others[pid] = seen
                continue
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    cmd = f.read(4096)
            except OSError:
                continue
            ids = [m for m in _RX_APPID.findall(cmd) if m != b"0"] if b"SteamLaunch" in cmd else []
            if ids:
                for m in ids:
                    out.setdefault(m.decode(), []).append(int(pid))
                launched.update(m.decode() for m in _RX_REAPER.findall(cmd) if m != b"0")
            else:
                others[pid] = seen + 1
        self.others, self.launched = others, launched
        return out


def narrowed(reapers):
    """The cores the game was limited to at launch, [] when it has them all. All its processes count: a game may tie
    its own threads to single cores, but not Wine's."""
    present, union = set(Cores.present()), set()
    for child in {c for pid in reapers for c in descendants(pid)}:
        try:
            union |= os.sched_getaffinity(child) & present
        except OSError:
            pass
    return sorted(union) if union and len(union) <= len(present) // 2 else []


def descendants(pid):
    seen, stack = [], [pid]
    while stack:
        current = stack.pop()
        try:
            tids = os.listdir(f"/proc/{current}/task")
        except OSError:
            continue
        for tid in tids:
            try:
                with open(f"/proc/{current}/task/{tid}/children", encoding="utf-8") as f:
                    children = [int(c) for c in f.read().split()]
            except (OSError, ValueError):
                continue
            for child in children:
                if child not in seen:
                    seen.append(child)
                    stack.append(child)
    return seen


def drm_fds(pid):
    """[fd] of one process that are GPU clients (DRM fdinfo, readable for our own uid)."""
    out, clients = [], set()
    try:
        fds = os.listdir(f"/proc/{pid}/fdinfo")
    except OSError:
        return out
    for fd in fds:
        try:
            # a game holds hundreds of files and reading them all took 166 ms (Far Cry 3): the link's name is enough
            if not os.readlink(f"/proc/{pid}/fd/{fd}").startswith("/dev/dri/"):
                continue
        except FileNotFoundError:
            continue
        except OSError:
            pass  # not allowed to look: read it
        try:
            text = raw(f"/proc/{pid}/fdinfo/{fd}")
        except OSError:
            continue
        client = _RX_CLIENT.search(text)
        if client and _RX_ENGINE.search(text) and client.group(1) not in clients:
            clients.add(client.group(1))  # several files can be the same client
            out.append(fd)
    return out


def gpu_clients(pid, fds):
    """{drm client id: (busy ns, GPU cycles or None)} read from only the given fds."""
    out = {}
    for fd in fds:
        try:
            text = raw(f"/proc/{pid}/fdinfo/{fd}")
        except OSError:
            continue
        m = _RX_ENGINE.search(text)
        c = _RX_CLIENT.search(text)
        if m and c:
            n = _RX_CYCLES.search(text)
            out[c.group(1)] = (int(m.group(1)), int(n.group(1)) if n else None)
    return out


def compositor_pids():
    """gamescope and its overlay: what they draw takes GPU time away from the game."""
    out = []
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return out
    for pid in pids:
        if read(f"/proc/{pid}/comm") in ("gamescope", "gamescope-wl", "mangoapp"):
            out.append(int(pid))
    return out


def frame_stats(frames):
    """(fps, 97th percentile frame time ms)"""
    if not frames:
        return 0.0, 0.0
    return 1000.0 * len(frames) / sum(frames), percentile(frames, 0.97)


class FrameRef:
    """The game's frame pacing at full clocks, to judge every step down against. Measured on the first BASE_S of
    frames after start (CPU at its ceilings, GPU at its top), or taken from what an earlier session learned.

    `goal()` is the FPS the steps must keep: the target, or what the game does at full clocks when that is less
    (8 of the 20 games saved on 2026-11-18 had p97 54-120 ms at 30 FPS targets: they do not hold 30, and 0.1.6
    then never lowered anything). The game's own FPS is taken from the median frame, so a loading hitch during the
    measure does not lower the goal.

    `cap` is a limit of the game's own under the target (a film at 30 FPS): there is nothing to gain over that. The rate
    stands still then, which it never does where the device is what is short (Metro 2033 on an 8 Gen 2, 2026-12-23: 82 % of the
    stretches of 6 s held at 30 FPS stay within 2.5 %, none of those at the device's limits)."""
    BASE_S = 10.0
    MIN_GOAL = 0.6  # never aim lower than this share of the target
    STILL_S = 6
    STILL = 0.025

    def __init__(self, probe, target, base_p97=None, base_fps=None):
        self.probe = probe
        self.target = target
        self.base = base_p97
        self.base_fps = base_fps
        self.cap = None
        self.t0 = time.monotonic()
        # Under gamescope's own frame limiter the app frame times it reports have lone spikes the screen does not
        # show (Yakuza 2026-11-18: no stutter seen, yet 3+ "slow frames" every few seconds pushed CPU and GPU to
        # their tops). Slow frames are only counted when that limiter is not the one holding the game.
        self.hitches = True
        self.excused = collections.deque(maxlen=200)  # (time, ms) of late frames that are not the GPU's doing
        self.cleared = collections.deque(maxlen=400)  # and of those only a little slow
        self.sorted_to = None  # CpuAuto has looked at the frames up to here: the GPU answers for those only

    def excuse(self, t, ms, late=True):
        (self.excused if late else self.cleared).append((t, ms))

    def window(self, seconds):
        """The frames the GPU answers for: the late ones that were the CPU's or a load's doing count as on time."""
        now = time.monotonic()
        frames = [ms for t, ms in self.probe.since(now - seconds) if self.sorted_to is None or t <= self.sorted_to]
        for t, ms in (*self.excused, *self.cleared):
            if now - t <= seconds and ms in frames:
                frames[frames.index(ms)] = 1000.0 / self.goal()
        return frames

    def update(self):
        if self.base is not None:
            return
        now = time.monotonic()
        if now - self.t0 < self.BASE_S:
            return
        frames = self.probe.window(self.BASE_S - 2)
        if len(frames) < max(self.target * 4 * self.MIN_GOAL, 8):
            self.t0 = now  # no frames (paused, loading): try again
            return
        self.base = frame_stats(frames)[1]
        self.base_fps = min(float(self.target), 1000.0 / percentile(frames, 0.5))

    def goal(self):
        if self.cap:
            return self.cap
        if self.base_fps and self.base_fps < self.target * 0.95:
            return max(self.base_fps, self.target * self.MIN_GOAL)
        return float(self.target)

    def best(self):
        """All there is to gain: the target, or the game's own limit. `goal` may be less, what the device can do here."""
        return self.cap or float(self.target)

    def still(self):
        """The FPS of the last STILL_S when they stood still, else None."""
        now, seconds = time.monotonic(), [[] for _ in range(self.STILL_S)]
        for t, ms in self.probe.since(now - self.STILL_S):
            seconds[min(max(int(now - t), 0), self.STILL_S - 1)].append(ms)
        if min(map(len, seconds)) < 5:
            return None
        rates = [frame_stats(frames)[0] for frames in seconds]
        rate = sum(rates) / len(rates)
        return rate if max(rates) - min(rates) <= rate * self.STILL else None

    def limit(self):
        return self.base * 1.10 + 1

    def tighten(self, p97):
        """Steady play shows a better 97th percentile than the one measured at the start: that one had a loading
        screen in it (Tears of the Kingdom, 2026-12-20: 56 ms at 30 FPS) and let stutter pass."""
        if self.base is not None and p97 < self.base * 0.9:
            decky.logger.info(f"frame pacing reference {self.base:.1f} -> {p97:.1f} ms")
            self.base = p97

    def enough(self, frames, seconds):
        return len(frames) >= self.goal() * seconds * 0.5

    def stats(self, seconds, gpu=False):
        """(fps, p97, slow frames) of the last `seconds`, None without enough frames (loading, paused). A slow
        frame takes over 1.5x the goal's frame time: one hitch moves no percentile of a few seconds, but the
        player sees it (TLOU 2026-11-18: GPU at 607-734 MHz passed every p97 check with 160 ms hitches).
        `gpu`: only what the GPU answers for."""
        frames = self.window(seconds) if gpu else self.probe.window(seconds)
        if not self.enough(frames, seconds):
            return None
        return frame_stats(frames) + (self.slow(frames),)

    def slow(self, frames):
        if not self.hitches:
            return 0
        slow_ms = 1500.0 / self.goal()
        return sum(1 for ms in frames if ms > slow_ms)

    def ok(self, seconds, fps_frac=0.97, gpu=False):
        """True/False when the last `seconds` hold the goal and the pacing, None without enough frames."""
        s = self.stats(seconds, gpu)
        if self.base is None or s is None:
            return None
        return s[0] >= self.goal() * fps_frac and s[1] <= self.limit() and s[2] == 0

    def fps(self, seconds):
        s = self.stats(seconds)
        return None if s is None else s[0]

    def usual_fps(self, seconds):
        """FPS with lone late frames (a wait for the disk) left aside. None without frames."""
        frames, now = self.probe.window(seconds), time.monotonic()
        for t, ms in self.excused:
            if now - t <= seconds and ms in frames:
                frames.remove(ms)
        late = 1400 / self.goal()
        usual = [ms for ms in frames if ms < late]
        if len(usual) < len(frames) * 0.8:
            usual = frames
        return 1000 * len(usual) / sum(usual) if len(usual) >= 3 else None

    def spare(self):
        """The share of the game's work that the target needs: under 1 when nothing holds the game back and it draws more
        frames than asked for. Always 1 under gamescope's limit, where the frame times can't be trusted (`hitches`)."""
        fps = self.fps(2.0) if self.hitches else None
        return self.target * 1.02 / fps if fps and fps > self.target * 1.08 else 1.0


class GpuAuto:
    """Locks the GPU (min = max) at the lowest clock where its busiest 100 ms of the last HOLD_S stays under TARGET.

    Measured 2026-11-12: Yakuza Like a Dragon -1.2 W at 85 % average busy, same frame times. In TLOU the first
    version (cap only max, 3-sample average, a step down every 0.5 s) moved the clock ~2.5x/s and the governor
    still moved it under the cap; p99 frame time 40 -> 47-49 ms. A fixed 734 MHz there gave 46 ms, so most of
    that is the lower clock itself (TLOU runs CPU then GPU in series), and the rest the switching. Hence: lock
    (no governor jumps under us), decide on the peak not the average, go up at once, go down one step only after
    DOWN_S below.

    With an FPS target (`ref`), busy % alone is not trusted: games that run CPU -> GPU in series, or Vela's
    GPU -> NPU -> GPU chain (Sifu, 2026-11-12), miss frames at a lower clock even at 55-70 % busy. Every step down
    is then checked on the frames CHECK_S later and undone when they got worse; that clock becomes a floor for a
    while (longer each time it fails). `control=False` only measures (busy, work) for the CPU controller.

    Where the driver counts cycles the work is known in MHz whatever the clock, and it is steady: its heaviest 0.3 s
    is 2-7 % over the average (Far Cry 3, Lies of P, 2026-12-22). So the clock is worked out from both (`asked`)
    instead of leaving 15 % free everywhere: Judgment's alley, 525 -> 443 MHz, 5.97 -> 5.57 W with the same frames.

    With `by_cause` (CpuAuto sorts the late frames) a CPU clock that moved meanwhile no longer voids a check: the
    frames the CPU lost are already left out.

    A clock that should do and still loses frames means that the GPU can't be busy that much in this game (it takes turns
    with the CPU or the NPU). Where the work is counted that is kept as `room`, the share of its time it may be busy,
    instead of as a clock: a heavier or lighter scene then gets its clock at once. It is eased off again after a while."""
    TARGET = 0.85
    FULL = 0.90    # of its time on average, by the work counted
    PEAK = 0.96    # and in the heaviest WIN_S
    WIN_S = 0.3
    GUARD = 0.95
    GUARD_WORK = 0.985  # the same guard where the work is counted, and sees a rise by itself
    ROOM_MIN = 0.3
    FLAT = 0.42   # of its top clock: a slower one saves next to nothing
    EASE = 1.06
    EASE_S = 90.0
    EASE_MAX_S = 900.0
    EASE_NEXT_S = 10.0
    HOLD_S = 2.0
    DOWN_S = 3.0
    DOWN_WORK_S = 1.0  # where the work is counted: `asked` looks back HOLD_S by itself
    CHECK_S = 4.0
    FLOOR_S = 90.0
    FLOOR_MAX_S = 900.0
    HITCHES = 3  # slow frames at one clock before its rate is judged
    HITCH_FRAMES = 300  # and frames seen at it (10 s at 30 FPS): Yakuza 2026-11-18 got a floor on 3 slow of 182
    CPU_STEP_S = 1.5  # no GPU step this soon after a CPU one: they take turns, so a lost frame has one cause
    CPU_QUIET_S = 6.0  # a CPU cap change this recent and the frames are not the GPU's to answer for
    JUMP_S = 0.5
    GUARD_WIN_S = 0.35
    EXT_S = 1.5
    HITCH_X = 3.0
    PERIOD_S = 0.1
    RULE = os.environ.get("EPJ_GPU_RULE", "avg")  # "peak": 0.1.6's rule also with an FPS target (bench A/B)
    LEAP = 3  # this many clocks above what the measured work needs: go down to one above it at once
    LOAD_S = 5.0  # this long around a load the frames say nothing about a clock
    CHECKS = True  # the frames are asked after every step down; False: only how busy it is counts (for comparisons)

    def __init__(self, gpu_path, freqs, reapers, control=True):
        self.path = gpu_path
        self.freqs = freqs
        self.shown = []  # the compositor's processes
        self.reapers = reapers
        self.control = control
        self.fds = {}
        self.pids_all = []  # every process of the game, for CpuMeter
        self.own = set()  # the pids in fds that are the compositor's, not the game's
        self.clients = {}
        self.last_t = None
        self.blind_t = None  # since when no GPU work of the game is seen
        # GPU work in MHz from the driver's cycle counter, None when it has none. Unlike busy % x cur_freq it does not
        # depend on the clock being read at the right moment: 2026-12-21 the same scene read 109-116 MHz at every
        # clock from 342 to 1100. `per_mhz` is how many counted cycles this GPU makes per nominal MHz (1.03-1.10).
        self.cycles = None
        self.per_mhz = None
        self.demand = collections.deque()  # (time, nominal MHz of work, for how long)
        self.single = 0.0  # until then only single steps (a leap lost frames)
        self.hist = []
        self.idx = None
        self.low_since = None
        self.written = None
        self.ext_floor = 0
        self.fps_floor = 0  # raised by CpuAuto when the FPS needs a faster GPU than busy % asks for
        self.top = None
        self.busy = 0.0
        self.ref = None  # FrameRef: steps down are checked on the frames
        self.ext_seen = None  # (min_freq value, since): a raised min_freq not written by us
        self.rates = {}  # GPU index -> [frames, slow frames] seen while it held that clock
        self.rated = collections.deque(maxlen=8)  # (time, GPU index, frames, slow frames) last added to it
        self.loaded = -1e9  # the last time the game was loading
        self.rate_idx = None
        self.rate_held = False
        self.rate_t = 0.0
        self.jump_t = 0.0
        self.check = None  # (time, index before) of the last step down, until it is judged
        self.by_cause = False  # CpuAuto tells whose doing each late frame is
        self.blamed = False    # CpuAuto: frames are short, and the last thing that went down is this clock
        self.hold = 0.0        # CpuAuto is watching a change of its own: no step down before
        self.direct = False    # CpuAuto had it at its top for a test: back to what the work asks for at once
        self.aside = False     # CpuAuto: the target is out of reach, the driver's own governor chooses
        self.span = None       # between these clocks
        self.room = self.FULL
        self.ease_at, self.ease_s = 0.0, self.EASE_S
        self.guard_idx = -1
        self.guard_until = 0.0
        self.guard_s = self.FLOOR_S
        self.changed = time.monotonic()
        self.works = collections.deque()  # (time, busy x MHz): how much GPU work the scene asks for
        self.buckets = []  # 10 s averages of that over the session
        self.bucket = []
        self.started = time.monotonic()
        self.refreshed = 0.0
        self.refresh_pids()

    @property
    def pids(self):
        return sorted(set(self.fds) - self.own)

    def refresh_pids(self, force=True):
        # Game processes and their GPU fds rarely change after start: every tick early on, then every 10 s.
        now = time.monotonic()
        age = now - self.started
        if not force and now - self.refreshed < (2 if age < 30 else 10 if age < 300 else 30):
            return
        self.refreshed = now
        fds = {}
        pids = {pid for reaper in self.reapers for pid in descendants(reaper)}  # one reaper can be under another
        for pid in pids:
            found = drm_fds(pid)
            if found:
                fds[pid] = found
        self.pids_all = sorted(pids)
        self.own = set()
        if fds:
            if not self.shown or any(not os.path.exists(f"/proc/{pid}") for pid in self.shown):
                self.shown = compositor_pids()
            for pid in self.shown:
                found = drm_fds(pid) if pid not in fds else None
                if found:
                    fds[pid] = found
                    self.own.add(pid)
        self.fds = fds

    def sample(self):
        clients = {}
        for pid, fds in self.fds.items():
            clients.update(gpu_clients(pid, fds))
        now = time.monotonic()
        busy = None
        self.cycles = None
        if self.last_t is not None and now > self.last_t:
            spent = cycles = 0
            for cid, (ns, cyc) in clients.items():
                old = self.clients.get(cid)
                if old is None or ns < old[0]:
                    continue
                spent += ns - old[0]
                if cyc is not None and old[1] is not None and cycles is not None:
                    cycles += max(cyc - old[1], 0)
                else:
                    cycles = None
            busy = min(max(spent / ((now - self.last_t) * 1e9), 0.0), 1.0)
            if cycles is not None:
                self.cycles = cycles / (now - self.last_t) / 1e6
                if spent > 0.05 * (now - self.last_t) * 1e9:
                    self.calibrate(cycles * 1e3 / spent)
        self.clients, self.last_t = clients, now
        return busy, now

    def calibrate(self, mhz):
        """`mhz`: cycles per busy us of the last sample, against the clock we hold (only when nothing moved it)."""
        if not self.written or self.stable_for() < 0.5:
            return
        if int(read(os.path.join(self.path, "cur_freq"), "0") or 0) != self.written:
            return
        ratio = mhz * 1e6 / self.written
        if 0.8 < ratio < 1.3:
            self.per_mhz = ratio if self.per_mhz is None else self.per_mhz * 0.95 + ratio * 0.05

    def work(self, seconds):
        """Average GPU work (busy x MHz) of the last `seconds`, None before there is any."""
        now = time.monotonic()
        vals = [w for t, w in self.works if now - t <= seconds]
        return sum(vals) / len(vals) if vals else None

    def typical_work(self):
        """The work of a normal moment of this session (80th percentile of its 10 s averages)."""
        return percentile(self.buckets, 0.8) if len(self.buckets) >= 3 else None

    def asked(self):
        """The clock (MHz) that the work of the last HOLD_S needs."""
        heavy = done = span = 0.0
        window = collections.deque()
        for t, work, d in self.demand:
            window.append((work * d, d))
            done, span = done + work * d, span + d
            while span - window[0][1] >= self.WIN_S * 0.95:
                old = window.popleft()
                done, span = done - old[0], span - old[1]
            if span >= self.WIN_S * 0.95:
                heavy = max(heavy, done / span)
        spare = self.ref.spare() if self.ref is not None else 1.0
        return max(self.mean_work(), heavy * self.FULL / self.PEAK) * spare / self.room

    def mean_work(self):
        """The work of the last HOLD_S, 0 where it is not counted."""
        time_s = sum(d for _, _, d in self.demand)
        return sum(w * d for _, w, d in self.demand) / time_s if time_s else 0.0

    def load(self, seconds):
        """How busy it was on average."""
        now = time.monotonic()
        busy = [b for t, b in self.hist if now - t <= seconds]
        return sum(busy) / len(busy) if busy else 0.0

    def spent(self, a, b):
        """For how long (ms) it was busy from `a` to `b` (s)."""
        total, end = 0.0, None
        for t, busy in reversed(self.hist):
            if end is not None:
                total += max(min(end[0], b) - max(t, a), 0.0) * end[1]
            end = (t, busy)
            if t <= a:
                break
        return total * 1000

    def tighten(self, room, now):
        """It has to rest more than it did."""
        if not self.CHECKS:
            return
        self.room = min(max(room, self.ROOM_MIN), self.room)
        self.ease_at, self.ease_s = now + self.ease_s, min(self.ease_s * 2, self.EASE_MAX_S)

    def allow(self, room, now):
        """What a test at full clocks says it may be busy for."""
        if room < self.room:
            self.tighten(room, now)
        elif self.CHECKS:
            self.room = min(room, self.FULL)

    def dear(self):
        """It has to rest, and a slower clock would save something."""
        return (self.control and self.room < self.FULL and self.idx is not None
                and self.freqs[self.idx] > self.freqs[-1] * self.FLAT)

    def back(self, room):
        """It was only tried out."""
        self.room, self.ease_s, self.direct = max(room, self.room), self.EASE_S, True

    def ease(self, now):
        if self.room >= self.FULL:
            return
        if self.check is None and self.written and self.stable_for() >= self.CHECK_S:
            seen, fps = (self.work(self.CHECK_S) or 0.0) * 1e6 / self.written, self.ref.fps(self.CHECK_S)
            if seen > self.room * 1.1 and fps and fps >= self.ref.best() * 0.985 and self.ref.ok(self.CHECK_S, gpu=True):
                decky.logger.info(f"gpu auto: {seen * 100:.0f} % busy with the frames on time, not {self.room * 100:.0f} % at most")
                self.room, self.ease_at = min(seen, self.FULL), min(self.ease_at, now + self.EASE_S)
        if now < max(self.ease_at, self.hold) or self.check is not None:
            return
        self.room = min(self.room * self.EASE, self.FULL)
        self.ease_at = now + self.EASE_NEXT_S
        if self.room == self.FULL:
            self.ease_s = self.EASE_S

    def full(self, seconds=1.0, least=0.965):
        """The GPU is what is short: busy all the time at the highest clock it may use."""
        if self.load(seconds) < least:
            return False
        if self.control and not self.aside:
            return self.idx is not None and self.top is not None and self.idx >= self.top
        top = int(read(os.path.join(self.path, "max_freq"), "0") or 0)
        return (self.work(seconds) or 0.0) * 1e6 >= top * 0.93

    def lock(self, hz):
        cur_max = int(read(os.path.join(self.path, "max_freq"), "0") or 0)
        order = ("max_freq", "min_freq") if hz > cur_max else ("min_freq", "max_freq")
        for name in order:
            write(os.path.join(self.path, name), hz)
        self.written = hz
        self.changed = time.monotonic()

    def stable_for(self):
        return time.monotonic() - self.changed

    def hitch_floor(self, now):
        """Hitches counted per GPU clock while it holds still. The 4 s check after a step only sees a hitch that
        comes at once; Sifu (Vela, 2026-11-18) held 452 MHz with 6 slow frames a minute against 2 at 627. When the
        current clock hitches HITCH_X times more often than the clocks above it did, the next clock up becomes a
        floor for a while (-1 when nothing changes)."""
        # the frames of the last second belong to the clock held when it began: a hitch itself sends the clock up
        # (busy 100 %), so judging by the clock at the end of the second never counted one
        idx, held = self.rate_idx, self.rate_held
        self.rate_t, self.rate_idx = now, self.idx
        self.rate_held = self.idx == idx and now - self.changed >= 1.0
        frames = self.ref.window(1.0)
        if idx is None or not held or len(frames) < self.ref.goal() * 0.5 or now - self.loaded < self.LOAD_S:
            return -1
        if not self.by_cause and now - CPU_CHANGED[0] < self.CPU_QUIET_S:
            return -1  # the CPU just moved (CpuAuto searching): its hitches are not this clock's
        # they come in bursts (Judgment 2026-12-23: 57 % within a second of the last one): one burst is one hitch, or a
        # single bad moment of the scene held the clock up for minutes
        st, slow = self.rates.setdefault(idx, [0, 0]), min(self.ref.slow(frames), 1)
        st[0] += len(frames)
        st[1] += slow
        self.rated.append((now, idx, len(frames), slow))
        above = [self.rates[i] for i in self.rates if i > idx]
        n_up, slow_up = sum(s[0] for s in above), sum(s[1] for s in above)
        if st[1] < self.HITCHES or st[0] < self.HITCH_FRAMES or n_up < 600:
            return -1
        if st[1] / st[0] <= self.HITCH_X * (slow_up + 1) / (n_up + 300):
            return -1
        floor = idx + 1
        self.rates[idx] = [0, 0]
        self.rated.clear()
        self.guard_idx, self.guard_until = floor, now + self.guard_s
        self.guard_s = min(self.guard_s * 2, self.FLOOR_MAX_S)
        decky.logger.info(f"gpu auto: {self.freqs[idx] // 1000000} MHz hitches {st[1]}/{st[0]} frames vs "
                          f"{slow_up}/{n_up} above, floor {self.freqs[floor] // 1000000} MHz")
        return floor

    def forget(self, t):
        """The game was loading at `t`: what its frames did around then is no clock's doing."""
        self.loaded, self.check = max(self.loaded, t), None
        while self.rated and t - self.rated[-1][0] < self.LOAD_S:
            _, idx, frames, slow = self.rated.pop()
            self.rates[idx][0] -= frames
            self.rates[idx][1] -= slow

    def worse(self, was):
        """Did the frames get worse than `was` ((fps, p97) before the step, or None)?"""
        now = self.ref.stats(self.CHECK_S, gpu=True)
        if now is None:
            return False  # loading, paused: nothing to judge
        if was is None:
            return self.ref.ok(self.CHECK_S, gpu=True) is False
        fps_floor = min(was[0], self.ref.best()) * (0.982 if self.by_cause else 0.97)
        p97_limit = max(self.ref.limit(), was[1] * 1.10 + 1)
        if now[0] < fps_floor or now[1] > p97_limit:
            return True
        return "hitch" if now[2] > was[2] else False

    def step(self, ceiling_hz, floor_hz):
        if not self.fds:
            return  # the game's GPU processes are not found yet: busy would read 0 and drive the clock down
        before = self.last_t
        busy, now = self.sample()
        if busy is None:
            return
        self.busy = busy
        if busy > 0.002:
            self.blind_t = None
        elif self.blind_t is None:
            self.blind_t = now
        elif now - self.blind_t > 2 and now - self.refreshed > 2:
            self.refresh_pids()  # no work seen: the game may have made a new GPU device (Proton, emulators)
        cur = int(read(os.path.join(self.path, "cur_freq"), "0") or 0)
        work = busy * (cur or 0) / 1e6
        if self.cycles is not None and self.per_mhz:
            work = self.cycles / self.per_mhz
            self.demand.append((now, work, now - before))
        else:
            self.demand.clear()
        while self.demand and now - self.demand[0][0] > self.HOLD_S:
            self.demand.popleft()
        self.works.append((now, work))
        while self.works and now - self.works[0][0] > 120:
            self.works.popleft()
        self.bucket.append(work)
        if now - self.started >= 10 * (len(self.buckets) + 1):
            if self.bucket:
                self.buckets.append(sum(self.bucket) / len(self.bucket))
                self.buckets = self.buckets[-360:]
            self.bucket = []
        self.hist = [(t, b) for t, b in self.hist if now - t <= self.HOLD_S] + [(now, busy)]
        if not self.control:
            return
        peak = max(b for _, b in self.hist)
        if self.ref is not None and self.RULE == "avg":
            # with the frames checking every step down, the average busy can lead: the peak of noisy 100 ms samples
            # kept Yakuza at ~1050 MHz where the average asked for ~830 (2026-11-13: -1.5 W instead of -2.2 W)
            peak = sum(b for _, b in self.hist) / len(self.hist)
        top = max(nearest_index(self.freqs, ceiling_hz), 0)
        self.top = top
        guard = self.guard_idx if now < self.guard_until else -1
        bottom = min(max(nearest_index(self.freqs, max(floor_hz or 0, self.ext_floor, self.fps_floor)), guard), top)
        if self.aside:
            span = (self.freqs[min(max(nearest_index(self.freqs, max(floor_hz or 0, self.ext_floor)), 0), top)], self.freqs[top])
            if span != self.span or int(read(os.path.join(self.path, "max_freq"), "0") or 0) != span[1]:
                self.span = span
                write(os.path.join(self.path, "min_freq"), self.freqs[0])  # never over the maximum on the way
                write(os.path.join(self.path, "max_freq"), span[1])
                write(os.path.join(self.path, "min_freq"), span[0])
            self.idx, self.written, self.check, self.low_since, self.changed = top, None, None, None, now
            return
        self.span = None
        if self.idx is None:
            self.idx = top
            self.lock(self.freqs[self.idx])
            return
        if self.check is not None and (self.blamed or now - self.check[0] >= self.CHECK_S):
            _, before, was, again, was_work = self.check
            self.check = None
            verdict = self.worse(was) if self.ref is not None and before > self.idx else False
            if self.blamed:
                verdict = before > self.idx
            elif verdict and not self.by_cause and now - CPU_CHANGED[0] < self.CHECK_S + 2:
                verdict = False  # the CPU caps changed during the check: no telling which one lost the frames
            if verdict == "hitch" and not again:
                # one more slow frame than before the step: a lone hitch also happens at full clocks (Sifu 2026-11-18
                # pinned 1050 MHz for 9 min on one); judge another CHECK_S, with the same "before"
                self.check, verdict = (now, before, was, True, was_work), False
            if verdict:
                # the frames got worse after this step: undo it, and keep that clock as a floor for a while
                leap = before - self.idx > 1
                if leap:
                    # the clocks in between were not tried: back up for a moment, then one at a time
                    self.guard_idx, self.guard_until, self.single = before, now + self.CHECK_S, now + 120
                elif was_work:
                    self.tighten(was_work * 1.01e6 / self.freqs[before], now)
                else:
                    self.guard_idx, self.guard_until = before, now + self.guard_s
                    self.guard_s = min(self.guard_s * 2, self.FLOOR_MAX_S)
                bottom = min(max(bottom, before), top)
                until = f"up to {self.room * 100:.0f} % busy" if was_work and not leap else f"{self.guard_until - now:.0f} s"
                decky.logger.info(f"gpu auto: {self.freqs[self.idx] // 1000000} MHz lost frames, back to "
                                  f"{self.freqs[before] // 1000000} MHz, {until}")
        self.blamed = False
        if self.CHECKS and self.ref is not None and self.ref.base is not None and now - self.rate_t >= 1.0:
            bottom = min(max(bottom, self.hitch_floor(now)), top)
        # the clock we locked, not cur_freq: the msm driver boosts the GPU on a missed fence deadline (a hitch), and
        # cur_freq then reads up to 1100 MHz for a moment; need = 1100 x busy jumped the lock to the top (Sifu,
        # 2026-11-18: 342 -> 1100 MHz on each hitch, then 40 s to come back down)
        need = (self.written or cur or self.freqs[self.idx]) * peak / self.TARGET
        counted = bool(self.demand) and self.ref is not None and self.RULE == "avg"
        if counted:
            self.ease(now)
            need = self.asked() * 1e6
        want = next((i for i, f in enumerate(self.freqs) if f >= need), len(self.freqs) - 1)
        recent = [b for t, b in self.hist if now - t <= self.GUARD_WIN_S]
        level = sum(recent) / len(recent)
        if counted and busy > self.PEAK and now - self.jump_t >= self.JUMP_S:
            # it can't do more work than its clock allows, but the frames tell how much is missing: the last three, or the
            # one on its way
            frames = self.ref.probe.window(0.5)[-3:]
            missing = max(sum(frames) / 3 if len(frames) == 3 else 0.0, self.ref.probe.pending()) * self.ref.best() / 1000
            if missing > (1.05 if min(b for _, b in self.hist[-2:]) > self.GUARD_WORK else 1.2):
                need = self.freqs[self.idx] * min(missing, 3.0) / self.room
                fast = next((i for i, f in enumerate(self.freqs) if f >= need), len(self.freqs) - 1)
                want = max(want, self.idx + 1, fast)
                self.jump_t = now
        elif not counted and level > self.GUARD and now - self.jump_t >= self.JUMP_S:
            # +2 at most every JUMP_S: during a hitch every 100 ms sample reads 100 % and +2 each one took Sifu
            # from 342 to 1050 MHz in half a second. And on GUARD_WIN_S, not one sample: one noisy 100 ms over 95 %
            # moved Yakuza 832 -> 967 -> 900 -> 832 MHz every ~8 s (2026-11-18)
            want = max(want, self.idx + 2)
            self.jump_t = now
        want = max(min(want, top), bottom)
        if want > self.idx:
            self.low_since = None
            self.check = None
        elif want < self.idx and self.direct:
            self.low_since = None
        elif want < self.idx:
            if self.low_since is None:
                self.low_since = now
            blocked = (not self.by_cause and now - CPU_CHANGED[0] < self.CPU_STEP_S or self.check is not None
                       or now < self.hold or self.ref is not None and self.ref.base is None)
            if now - self.low_since < (self.DOWN_WORK_S if counted else self.DOWN_S) or blocked:
                want = self.idx
            else:
                far = self.idx - want
                step = far - 1 if far >= self.LEAP and counted and now > self.single else 1
                want, self.low_since = self.idx - max(step, 1), now
                if self.ref is not None and self.CHECKS:
                    self.check = (now, self.idx, self.ref.stats(self.CHECK_S, gpu=True), False, self.mean_work())
        else:
            self.low_since = None
        self.direct = False
        cur_max = int(read(os.path.join(self.path, "max_freq"), "0") or 0)
        cur_min = int(read(os.path.join(self.path, "min_freq"), "0") or 0)
        if cur_min != self.written and cur_min > self.freqs[want]:
            # someone else raised the floor (Vela's GPU floor): follow it instead of fighting it. min_freq also
            # reads the driver's fence-deadline boost for a moment, so only a value that stays EXT_S counts.
            if self.ext_seen is None or self.ext_seen[0] != cur_min:
                self.ext_seen = (cur_min, now)
            elif now - self.ext_seen[1] >= self.EXT_S:
                self.ext_floor = cur_min
                want = nearest_index(self.freqs, cur_min)
                self.low_since = None
                self.check = None
        else:
            self.ext_seen = None
        if want != self.idx or cur_max != self.freqs[want] or (cur_min != self.freqs[want] and self.ext_seen is None):
            if want >= self.idx + 3:
                decky.logger.info(f"gpu auto: jump {self.idx}->{want} busy {busy:.2f} level {peak:.2f} cur {cur} "
                                  f"min {cur_min} max {cur_max} written {self.written} bottom {bottom}")
            self.idx = want
            self.lock(self.freqs[want])


class FrameProbe:
    """App frame times from gamescope's messages to mangoapp, without taking them off the queue (the Steam
    overlay keeps working). Needs root. kprobes/eprobes on msgsnd are refused on Armada's kernel; the syscall
    tracepoint works. gamescope sends one message per display refresh (60/s) from two threads, and only one
    thread's buffer still holds the message when we read it, so the app frame time (u64 at msgp+16) is read from
    gamescope's memory right after each event, invalid reads are dropped and repeats are deduplicated."""
    TRACING = "/sys/kernel/tracing"
    INST = TRACING + "/instances/energia-por-jogo"
    EVENT = "syscalls/sys_enter_msgsnd"
    _RX = re.compile(rb"-(\d+)\s+\[\d+\].*msgp: (0x[0-9a-f]+)")

    def __init__(self):
        self.lock = threading.Lock()
        self.frames = collections.deque()
        self.stop = False
        self.fd = None
        self.mems = {}
        self.last = None
        self.late = threading.Event()  # set once for every frame that takes longer than late_ms: auto_run looks at once
        self.late_ms = 0.0
        self.close_event()
        os.mkdir(self.INST)
        try:
            self._w("buffer_percent", "0")  # wake on every event: read the message before gamescope reuses it
        except OSError:
            pass
        self._w(f"events/{self.EVENT}/filter", 'comm ~ "gamescope*"')
        self._w(f"events/{self.EVENT}/enable", "1")
        self.fd = os.open(self.INST + "/trace_pipe", os.O_RDONLY | os.O_NONBLOCK)
        threading.Thread(target=self.run, name="epj-frames", daemon=True).start()

    def _w(self, name, value):
        with open(os.path.join(self.INST, name), "w", encoding="utf-8") as f:
            f.write(value)

    def close_event(self):
        try:
            self._w(f"events/{self.EVENT}/enable", "0")
        except OSError:
            pass
        try:
            os.rmdir(self.INST)
        except OSError:
            pass

    def run(self):
        buf, told = b"", 0.0
        fd = self.fd
        while not self.stop:
            try:
                ready, _, _ = select.select([fd], [], [], 0.5)
                if not ready:
                    continue
                buf += os.read(fd, 65536)
            except BlockingIOError:
                continue
            except OSError:
                break
            *lines, buf = buf.split(b"\n")
            for line in lines:
                m = self._RX.search(line)
                if not m:
                    continue
                tid = m.group(1)
                try:
                    f = self.mems.get(tid)
                    if f is None:
                        f = self.mems[tid] = open(f"/proc/{int(tid)}/mem", "rb", buffering=0)
                    ns = int.from_bytes(os.pread(f.fileno(), 8, int(m.group(2), 16) + 16), "little")
                except (OSError, ValueError, OverflowError):
                    old = self.mems.pop(tid, None)
                    if old:
                        old.close()
                    continue
                if 1000000 < ns < 1000000000:
                    with self.lock:
                        if ns != self.last:  # one message per refresh: the same frame comes more than once
                            self.frames.append((time.monotonic(), ns / 1e6))
                        self.last = ns
            with self.lock:
                last = self.frames[-1][0] if self.frames else told
            if self.late_ms and last != told and (time.monotonic() - last) * 1000 > self.late_ms:
                told = last
                self.late.set()
        for f in self.mems.values():
            f.close()

    def window(self, seconds):
        """Frame times (ms) of the last `seconds`, one per app frame."""
        now = time.monotonic()
        out = []
        with self.lock:
            while self.frames and now - self.frames[0][0] > 30:
                self.frames.popleft()
            for t, ms in reversed(self.frames):
                if now - t > seconds:
                    break
                out.append(ms)
        return out[::-1]

    def since(self, t):
        """[(time, frame time ms)] of the frames that came after `t`, oldest first."""
        out = []
        with self.lock:
            for frame in reversed(self.frames):
                if frame[0] <= t:
                    break
                out.append(frame)
        return out[::-1]

    def pending(self):
        """For how long (ms) the next frame has been on its way."""
        with self.lock:
            return (time.monotonic() - self.frames[-1][0]) * 1000 if self.frames else 1e9

    def close(self):
        self.stop = True
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None
        self.close_event()


class CpuSteps:
    """CPU clocks for an FPS target: down slowly while the frames hold, up at once when they do not. Since 0.4.0 only
    where the work of a thread can't be measured (see CpuAuto).

    Replaces FpsAuto (0.1.6-0.2.8), which lowered the small cores first, then the big ones, and kept what it found.
    Two things made that end at the ceilings in 33 of the 36 profiles learned by 2026-12-20: every passing slip raised
    the saved floor, and one cluster alone saves next to nothing. Judgment, 2026-12-21, same street, 30.0 FPS each:
    2227/2438 MHz 7.2 W, 2227/1017 7.3 W, 960/2438 7.0 W, 960/1017 5.7 W, 748/1017 5.4 W but 29.7 FPS. The scheduler
    puts the main thread on whichever cluster is faster, so both have to come down together.

    `ladder` is the list of (small, big, ...) clock pairs from the lowest to the ceilings; `pos` is where we are.
    - up: frames are looked at every CHECK_S over the last FAST_S. Short of the goal: up by what is missing; far
      short: the ceilings.
    - back: a raise is first taken as a passing moment (a shader, a turn into a heavier street). After BACK_S of good
      frames it goes half the way back to where it was, and so on, instead of 4 s per rung from the ceilings; slipping
      again within TRIAL_S means it was not passing, and the way down is the slow one.
    - stall: one frame of STALL_X goals among normal ones is a load from storage, not a clock: up for BACK_S, back to
      the same rung, nothing remembered against it.
    - down: one rung after STEP_S of good frames, two while far from any rung that ever failed.
    - memory: a rung that failed is not tried again for `retry` seconds, which doubles each time it fails again
      (RETRY_S to RETRY_MAX_S), and is forgotten when the scene gets clearly lighter.
    - room: it never lives on the lowest rung that holds but ROOM rungs over the highest one that failed, and never
      under rung ROOM. Without it (2026-12-21, Judgment turning the camera, 100 s): 5.63 W against 0.2.8's 6.65, but
      2 frames over 50 ms (89 and 65 ms) against none. Smooth play comes first.
    Busy percentages do not decide anything here: Judgment's main thread reads 85-94 % at any clock because it spins
    while it waits for the next frame."""
    LIVE = False
    broken = False
    CHECK_S = 0.25
    FAST_S = 0.7
    STEP_S = 4.0
    SETTLE_S = 0.8  # frames from before a change do not count for it
    COOL_S = 6.0    # after a raise, before going down again
    RETRY_S = 180.0  # every new try risks a slow frame
    RETRY_MAX_S = 1800.0
    ROOM = 2
    FLOOR_S = 45.0        # the GPU floor is let go one clock at a time after this long without a slip
    FLOOR_NEXT_S = 15.0   # and then one every this long
    FLOOR_MAX_S = 720.0
    UNEVEN = 1.35   # a frame this much over the goal's time, on the way down, is the first sign
    FAR = 0.80      # and under which it goes to the ceilings
    LIGHT = 0.75    # GPU work under this share of what it was at the failure: another scene, forget it
    LEARN_S = 60.0
    BACK_S = 2.0
    TRIAL_S = 10.0
    STALL_X = 3.5

    def __init__(self, target, policies, ceilings, learned, on_learned, ref, meter=None):
        self.target = target
        self.ref = ref
        self.meter = meter
        self.on_learned = on_learned
        self.pols = {p["id"]: p for p in policies}
        self.order = sorted(self.pols)
        self.fps = 0.0
        self.state = "base"
        self.idle_fault = False
        self.busy_with_cores = False
        self.gpu_floor = 0
        self.floor_t = 0.0     # the last raise or release of the GPU floor
        self.floor_low = -1e9  # the last release
        self.floor_wait = self.FLOOR_S
        self.failed = {}  # rung -> [monotonic time it may be tried again, wait, GPU work then]
        self.spent = collections.Counter()  # rung -> seconds held with good frames, for what is learned
        self.saved_pos = None
        self.t = time.monotonic()
        self.changed = self.raised = self.good_since = self.learn_t = self.t
        self.ceil = {}
        self.ladder = []
        self.pos = 0
        self.raises = 0
        self.pace = collections.deque(maxlen=6)
        self.pace_t = 0.0
        self.back = None    # rung to return to once the frames are good again
        self.trial = -1e9   # when it last returned
        self.stall = False
        self.settled = False  # `back` is known to hold: it was only a stall
        self.set_ceilings(ceilings, write_now=False)
        self.pos = len(self.ladder) - 1
        cpu = (learned or {}).get("cpu") or {}
        if (learned or {}).get("v") == 3 and all(str(pid) in cpu for pid in self.pols):
            # one rung over what held most of the earlier sessions; from there it adapts in seconds
            self.pos = min(self.rung_for({pid: int(cpu[str(pid)]) for pid in self.pols}) + 1, len(self.ladder) - 1)
            self.state = "hold"
        self.write_all()

    def close(self):
        pass

    def full(self, now):
        self.back = None
        self.move(len(self.ladder) - 1, now)

    def steady(self):
        return self.state == "hold" and not self.idle_fault

    # ---- the ladder
    def set_ceilings(self, ceilings, write_now=True):
        now = {pid: self.khz(pid) for pid in self.pols} if self.ladder else None
        self.ceil = {pid: at_most(p["freqs"], ceilings.get(pid, p["freqs"][-1])) for pid, p in self.pols.items()}
        self.ladder = self.build()
        self.failed = {}
        self.back = None
        self.spent.clear()
        if now is not None:
            self.pos = len(self.ladder) - 1 if self.state == "base" else self.rung_for(now)
        if write_now:
            self.write_all()

    def build(self):
        """From the ceilings down: each rung lowers the cluster with the higher clock, so they come down together."""
        freqs = {pid: [f for f in p["freqs"] if f <= self.ceil[pid]] for pid, p in self.pols.items()}
        cur = {pid: len(freqs[pid]) - 1 for pid in self.pols}
        out = [tuple(freqs[pid][cur[pid]] for pid in self.order)]
        while True:
            can = [pid for pid in self.order if cur[pid] > 0 and freqs[pid][cur[pid] - 1] >= self.lowest()]
            if not can:
                break
            pid = max(can, key=lambda q: (freqs[q][cur[q]], q))
            cur[pid] -= 1
            out.append(tuple(freqs[q][cur[q]] for q in self.order))
        return out[::-1]

    def lowest(self):
        return 700000  # under it a frame only takes longer to compute: 748/1017 MHz was already past Judgment's knee

    def rung_for(self, khz):
        best = 0
        for i, rung in enumerate(self.ladder):
            if all(f <= khz[pid] for f, pid in zip(rung, self.order)):
                best = i
        return best

    def khz(self, pid):
        return self.ladder[self.pos][self.order.index(pid)]

    def caps(self):
        return {str(pid): self.khz(pid) for pid in self.order}

    def write_all(self):
        CPU_CHANGED[0] = time.monotonic()
        for pid in self.order:
            write(os.path.join(self.pols[pid]["path"], "scaling_max_freq"), self.khz(pid))

    def move(self, pos, now):
        pos = min(max(pos, 0), len(self.ladder) - 1)
        if pos != self.pos:
            self.pos, self.changed = pos, now
            self.write_all()

    # ---- what is learned: where most of the good time was spent, never one bad moment
    def learned_entry(self, cpu):
        entry = {"cpu": cpu, "p97": round(self.ref.base, 2), "v": 3}
        if self.ref.base_fps:
            entry["fps"] = round(self.ref.base_fps, 1)
        return entry

    def learn(self, now):
        if now - self.learn_t < self.LEARN_S:
            return
        self.learn_t = now
        total = sum(self.spent.values())
        if total < self.LEARN_S:
            return
        acc = 0
        for rung in sorted(self.spent):
            acc += self.spent[rung]
            if acc >= total * 0.7:
                break
        if rung != self.saved_pos:
            self.saved_pos = rung
            self.on_learned(self.learned_entry({str(pid): f for pid, f in zip(self.order, self.ladder[rung])}))

    # ---- deciding
    def not_the_clocks(self, gpu_auto):
        """The game's threads and the GPU both rest while the FPS is low: loading, a cutscene at its own rate."""
        crit = self.meter.crit(3.0) if self.meter is not None else None
        if crit is None or gpu_auto is None or not gpu_auto.hist:
            return False
        return crit + sum(b for _, b in gpu_auto.hist) / len(gpu_auto.hist) < 0.7

    def lost(self):
        """Share of the goal under which the last FAST_S is a slip: one frame and a half missing (0.93 at 30 FPS, 0.96
        at 60, where 0.93 let two seconds at 56 FPS pass in Far Cry 3)."""
        return 1 - 1.5 / (self.ref.goal() * self.FAST_S)

    def bad(self, now):
        """How many rungs up the last frames ask for (0: they are fine, None: nothing to judge)."""
        span = min(self.FAST_S, now - self.changed - 0.2)
        if span < 0.35:
            return 0
        frames = self.ref.probe.window(span)
        goal = self.ref.goal()
        if len(frames) < 3:
            return None
        fps, _ = frame_stats(frames)
        self.fps = fps
        self.stall = False
        if fps < goal * self.lost():
            longest = max(frames)
            rest = sorted(frames)[:-1]
            if longest * goal > self.STALL_X * 1000 and frame_stats(rest)[0] >= goal * self.lost():
                self.stall = True
                return len(self.ladder)
        slow = self.ref.slow(frames)
        last = frames[-3:]
        if min(last) > 1250 / goal:  # three in a row: no need to wait for the average
            return len(self.ladder) if sum(last) > 4500 / goal else 4
        if fps < goal * self.FAR:
            return len(self.ladder)
        if fps < goal * self.lost():
            return 2 + int((1 - fps / goal) * 20)
        return 1 if slow >= 2 else 0

    def step(self, probe, gpu_auto):
        now = time.monotonic()
        dt, self.t = now - self.t, now
        if self.state == "base":
            if self.ref.base is not None:
                self.state, self.changed, self.good_since = "down", now, now
            self.fps = frame_stats(probe.window(1.0))[0]
            return
        if gpu_auto is not None:
            gpu_auto.fps_floor = self.gpu_floor
        up = self.bad(now)
        if up is None:
            self.good_since = now
            return
        gpu_can = (gpu_auto is not None and gpu_auto.control and gpu_auto.idx is not None and gpu_auto.top is not None
                   and gpu_auto.idx < gpu_auto.top)
        gpu_busy = sum(b for _, b in gpu_auto.hist) / len(gpu_auto.hist) if gpu_auto is not None and gpu_auto.hist else 0
        if up:
            self.good_since = now
            self.idle_fault = self.not_the_clocks(gpu_auto)
            if self.idle_fault or self.busy_with_cores:
                return
            if gpu_busy >= 0.93 and (gpu_can or self.at_top()):
                return  # the GPU is what is short: GpuAuto raises it
            if self.at_top():
                if not self.stall and now - self.raised > 3:
                    self.back = None
                if gpu_can and up > 1 and now - self.changed > 3:
                    floor, self.gpu_floor = self.gpu_floor, gpu_auto.freqs[gpu_auto.idx + 1]
                    self.changed = now
                    if now - self.floor_low < 30:
                        self.floor_wait = min(self.floor_wait * 2, self.FLOOR_MAX_S)  # let go too early
                    self.floor_t = now
                    if floor == self.gpu_floor:
                        return
                    decky.logger.info(f"cpu auto: at the ceilings, GPU floor -> {self.gpu_floor // 1000000} MHz")
                return
            self.raises += 1
            rising = self.back is not None and now - self.raised < 3  # one slip that needed more than one raise
            self.raised = now
            if rising:
                pass
            elif self.stall:
                self.back = self.pos if self.back is None else self.back
                self.settled = True
            else:
                self.fail(now, gpu_auto)
                again = now - self.trial < self.TRIAL_S
                self.back = None if again else self.pos + 1 + self.ROOM
                self.settled = False
            self.move(self.pos + up, now)
            self.state = "recover"
            return
        self.idle_fault = False
        self.release_floor(now, gpu_auto)
        self.spent[self.pos] += dt
        self.learn(now)
        if self.back is not None and not self.busy_with_cores:
            if self.back >= self.pos:
                self.back = None
            elif now - max(self.good_since, self.changed + 0.4) >= self.BACK_S:
                self.move(self.back if self.settled else (self.pos + self.back) // 2, now)
                self.trial = self.good_since = now
                if self.pos <= self.back:
                    self.back = None
                self.state = "down"
            return
        if self.busy_with_cores or now - self.raised < self.COOL_S:
            return
        if now - max(self.good_since, self.changed + self.SETTLE_S) < self.STEP_S:
            return
        stats = self.ref.stats(self.STEP_S)
        if stats is None:
            return
        if self.ref.base_fps and stats[0] > self.ref.base_fps * 1.03:
            self.ref.base_fps = min(stats[0], float(self.target))  # it does better than at the start (loading, a menu)
        if self.at_top() and stats[0] >= self.ref.goal() * 0.985 and stats[1] > self.ref.limit():
            # at the ceilings the pacing is what the game does here: the reference came from a lighter scene
            decky.logger.info(f"frame pacing reference {self.ref.base:.1f} -> {stats[1]:.1f} ms")
            self.ref.base = stats[1]
        if stats[0] < self.ref.goal() * 0.985 or stats[1] > self.ref.limit():
            # not a slip, but this rung does not really hold: one up, and remember it
            if not self.at_top() and gpu_busy < 0.93 and not self.not_the_clocks(gpu_auto):
                self.fail(now, gpu_auto)
                self.raised = now
                self.move(self.pos + 1, now)
            self.good_since = now
            return
        uneven = [f for f in self.ref.probe.window(self.STEP_S) if f > self.UNEVEN * 1000 / self.ref.goal()]
        if uneven and self.ref.hitches:
            self.good_since = now
            if len(uneven) > 1 and not self.at_top() and self.pos < self.tried_from(now) + self.ROOM:
                self.fail(now, gpu_auto)  # near the lowest that held: it starts here
                self.raised = now
                self.move(self.pos + self.ROOM, now)
            return
        if gpu_auto is not None and gpu_auto.control and gpu_auto.check is not None:
            return  # the GPU is being judged on the same frames
        if now - self.pace_t >= 10:
            self.pace_t = now
            self.pace.append(stats[1])
            if len(self.pace) == self.pace.maxlen:
                self.ref.tighten(statistics.median(self.pace))
        below = self.next_down(now, gpu_auto)
        if below is None:
            self.state = "hold"
            return
        self.state = "down"
        self.move(below, now)

    def release_floor(self, now, gpu_auto):
        """One heavy moment used to keep the GPU up for the rest of the session (RoboCop 2026-12-21: 900 MHz, 55 % busy)."""
        if not self.gpu_floor or gpu_auto is None or self.busy_with_cores or now - self.floor_t < self.floor_wait:
            return
        lower = [f for f in gpu_auto.freqs if f < self.gpu_floor]
        self.gpu_floor = max(lower) if len(lower) > 1 else 0
        self.floor_low, self.floor_t = now, now - self.floor_wait + self.FLOOR_NEXT_S
        gpu_auto.fps_floor = self.gpu_floor
        decky.logger.info(f"cpu auto: no slip, GPU floor -> {self.gpu_floor // 1000000} MHz")

    def at_top(self):
        return self.pos >= len(self.ladder) - 1

    def fail(self, now, gpu_auto):
        wait = min(self.failed[self.pos][1] * 2, self.RETRY_MAX_S) if self.pos in self.failed else self.RETRY_S
        work = gpu_auto.work(3.0) if gpu_auto is not None else None
        self.failed[self.pos] = [now + wait, wait, work]

    def tried_from(self, now):
        """The lowest rung not known to fail."""
        blocked = [r for r, f in self.failed.items() if now < f[0]]
        return max(blocked) + 1 if blocked else self.ROOM

    def next_down(self, now, gpu_auto):
        """The rung to try next, None to stay."""
        if self.pos == 0:
            return None
        work = gpu_auto.work(4.0) if gpu_auto is not None else None
        for rung, (until, wait, then) in list(self.failed.items()):
            if rung < self.pos and then and work is not None and work < then * self.LIGHT:
                del self.failed[rung]  # a much lighter scene
        # a rung that failed also rules out everything under it
        blocked = [r for r, f in self.failed.items() if r < self.pos and now < f[0]]
        floor = min(max(blocked) + 1 + self.ROOM if blocked else self.ROOM, len(self.ladder) - 1)
        if floor >= self.pos:
            return None
        far = not self.failed and self.pos - floor >= 5
        return max(self.pos - (2 if far else 1), floor)


class CpuAuto:
    """The lowest CPU clocks that give the game's threads the time they need, worked out ten times a second.

    Until 0.3.1 (CpuSteps) the clocks went down until a frame was late, and that place was remembered for the game. Slow,
    every try risks a stutter, and a frame that was late for another reason (a load, the GPU) kept the clocks up:
    Judgment, 2026-12-22, stayed at its ceilings for minutes in a still scene (7.9 W) that runs the same at 1152/1209
    MHz (6.4 W). WorkMeter says how much the busiest threads really do, so the clock is known without trying, and for
    this moment, not for the game:

    - need: over the last SLOW_S a thread may work FULL of its time, WIN in the busiest LOOKS_S of it, and PEAK in the
      heaviest frames (one in twenty). The one that asks for the most leads.
    - up as soon as it is asked for. A thread that takes all it gets while the frames fall BEHIND has its cores at their
      ceiling at once, for RUSH_S: by then its work is known. Down when nothing in the last SLOW_S asked for more.
    - which cores: the smallest that can do it at all (STAY). If frames get late at their ceiling, for a while only with
      some time to spare (LEAVE). The bigger ones stay at a clock that is slower than those, or the scheduler moves the
      thread there, where the same work takes twice the energy (0.21 against 0.46 nJ per cycle).
    - floor: under a third of its top clock a small core saves nothing: the same energy for the same work, only later.
    - LOCK: minimum = maximum, so the kernel's governor has nothing left to choose. Under a mere ceiling schedutil goes
      to those clocks that save nothing: the same frames took 15.4 ms of work instead of 7.6 at the same power (a made-up
      load at 30 FPS, 2026-12-22). It stays the governor all the same: only under schedutil the kernel looks for the
      thriftiest core for each thread. The performance governor sent work to the big cores, +0.1 W.
    - hogs: a thread that takes all it gets at any clock while the frames are on time (streaming, shaders) is not what
      they wait for. It is served for CREDIT_S, or as long as the game loads, and then left out.
    - heavy frames: some games have one every few seconds with twice the work. The work of every frame that took longer than
      it may is measured, and for HEAVY_S the clock stays fast enough to have had them READY in time, all but one a
      minute, or more of them where most of what is late has another reason (Lies of P with Vela: its GPU -> NPU -> GPU
      chain). Frames that no clock would have saved, or that no thread worked longer on, change nothing here.
    - turns within a frame: the threads may hand it on to each other, and none of them is busy all the time (Judgment,
      2026-12-23: in frames of 47-73 ms the busiest one worked 70 % of the time, some thread 90 %, against 45 % usually). So
      a late frame in which they worked TOGETHER for longer than usual is the CPU's too.
    - late frames come in bursts: after one that was the CPU's, the clocks stay fast enough to have had it on time for PUSH_S.
      The first one of a burst is late all the same. Where they keep coming (MANY within HEAVY_S) the floor is EDGE times as
      high: 60-73 % of them would have been on time at 1555 MHz instead of 1152 (Judgment), and the ceiling saves few more.
    - some games pace their frames worse the faster the CPU is (Far Cry 2, 2026-12-23: 25-45 frames a minute over 20 ms at 1152
      MHz, 100 at 2227, whoever sets the clocks). So the push has to be a cure: when of the last CURES frames that were late
      in spite of it fewer than half were the CPU's, there is none for USELESS_S, twice as long each time.
    - frames short with nothing at its limit: undo the last thing that was eased. If nothing was, the CPU and the GPU may
      be taking turns, or it is a film at 30 FPS: everything goes to the top for TEST_S. Not back: the clocks are not the
      reason, and it is not tried again for a while. Back: `margin` keeps the cores at their ceiling, which costs far less
      than a faster GPU, and the GPU may only be busy for what that leaves of a frame's time. The threads take turns then
      too: those with CHAIN of the lead's work get its speed, or what it gains is lost on the slower cores of the others.
    - `margin` is eased off again, one STEP at a time, and kept with the game: it is a proportion, not a clock, so it holds
      in every scene.
    - a target out of reach (`limit`): clocks that are just enough for the frames as they come keep them from coming faster.
      Metro 2033's benchmark at 60 FPS on an 8 Gen 2, 2026-12-23, had 42.0 FPS, against 46.5 without the plugin at the same
      power. So everything goes up. Where the GPU can't do more, the CPU still gets only what it needs. In any other case the
      clocks are left to the system after TIGHT_S (`aside`), as without the plugin, until the target has been held for LIMIT_S.
      The threads are left alone meanwhile, for the counters cost the game something too: up to 7 us each time a thread goes to
      sleep and comes back, 6000 times a second for the busiest one there.
    - when the rate stands still under the target and neither the CPU nor the GPU is busy all the time, it is the game's own
      limit (FrameRef.cap), and clocks that are enough for that are enough. Every now and then a test at full clocks shows whether
      it still is."""
    LIVE = True      # wants every pass
    LOCK = os.environ.get("EPJ_CPU_LOCK", "1") == "1"
    FULL = 0.90
    WIN = 0.95
    PEAK = 0.98
    LOOKS_S = 0.3
    SLOW_S = 2.0
    SLACK = 1.03     # this much too slow is left alone, or it would go back and forth between two clocks
    ALL = 0.95       # a thread this busy may want any amount more
    LEAP = 1.4       # with its cores at the ceiling: this much more, from the next bigger ones
    RUSH_S = 0.6
    BEHIND = 1.2     # frames this much over their time are falling behind
    LONG = 1.1       # and these are worth a look
    STAY = 1.1       # their ceiling may be this much under the need: that is all of a thread's time
    LEAVE = 0.9
    FAST_S = 0.7
    LONG_S = 3.0
    LATE = 1.4
    READY = 1.2      # a heavy frame should be ready within this many times what it may take
    GUILTY = 0.92
    HEAVY_S = 120.0
    SPARED = 1.0     # so many heavy frames a minute may be late
    OTHERS = 0.2     # and this many for each one that is late for another reason: among those a few more don't show
    STALL = 2.5      # a frame this many times over its time is a load, not a clock
    LOAD_S = 5.0     # and for this long before and after one, a heavy frame says nothing about the scene
    CROWD = 1.6      # times the usual cores' worth of work,
    DRAWS = 0.75     # and less than this of the usual GPU work: it is loading
    TOGETHER = 0.8   # of a late frame some thread worked, and more than usual: they took turns
    PUSH_S = 3.0     # after a late frame of the CPU's
    BESIDE = 0.0     # of the small cores' speed then: what the bigger ones have
    CURES = 12
    USELESS_S = 120.0
    USELESS_MAX_S = 900.0
    MANY = 3
    FEW = 1          # so many or less, and the floor comes down again
    EDGE = 1.34
    STRIKES = 2      # late frames at the ceiling of the smaller cores
    STRIKE_S = 20.0
    HOG_S = 1.2
    CREDIT_S = 10.0
    SHORT_S = 1.0
    TEST_S = 1.6
    CALM_S = 30.0    # this soon after a load, what one test says about taking turns
    PROOF_S = 10.0   # is only tried out for this long,
    AGAIN_S = 120.0  # and counts when another one says so within this: the frames may have come back by themselves
    QUIET_S = 20.0
    QUIET_MAX_S = 600.0
    STEP = 1.08
    MARGIN_MAX = 4.0
    CHAIN = 0.33
    WATCH_S = 4.0    # after easing something, its effect shows within this time
    EASE_S = 60.0
    EASE_MAX_S = 900.0
    FIRST_S = 15.0   # the first way down in a game not seen before: one clock every FIRST_STEP_S
    FIRST_STEP_S = 0.6
    LEARN_S = 60.0
    THRIFTY = 0.33   # of the small cores' top clock: a slower one saves nothing
    BIG = 0.0        # of the small cores' speed: what the bigger ones have at least, for the work that spills over to them
    HELD = 0.98      # of the target, over LONG_S: it is held
    LIMIT_S = 2.0    # for so long, and the clocks may come down again; twice as long when that was too soon
    LIMIT_MAX_S = 60.0
    SOON_S = 10.0    # too soon: the frames were short again within this time
    AGO_S = 60.0     # at the limit so short a while ago: no waiting
    TIGHT_S = 2.5    # at the limit the threads are looked at for so long, and then left alone
    PEEK_S = 30.0    # nothing of the game's own holds it back: not looked at again before this, twice as long each time
    PEEK_MAX_S = 600.0
    CAP_S = 20.0     # what looked like the game's own limit was not: not before this again, twice as long each time
    CAP_MAX_S = 600.0
    MARK = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "clocks-locked")

    def __init__(self, target, policies, ceilings, learned, on_learned, ref, meter=None):
        self.target = target
        self.ref = ref
        self.on_learned = on_learned
        self.meter = meter
        self.work = WorkMeter(meter, policies)
        self.pols = {p["id"]: p for p in policies}
        self.cpus = {q: frozenset(parse_cpus(p["cpus"])) for q, p in self.pols.items()}
        self.order = sorted(self.pols, key=lambda q: (self.speed(q, -1), q))  # the small cores first
        now = time.monotonic()
        self.t = self.started = self.begun = self.changed = self.judged = now
        self.fps = 0.0
        self.state = "base"
        self.idle_fault = False
        self.busy_with_cores = False
        self.broken = False
        self.gpu = None
        self.ceil, self.low, self.at = {}, {}, {}  # policy -> index into its clocks
        self.moved = {}        # policy -> when its clock last changed
        self.asleep = set()    # policies whose cores are all off: nothing to write
        self.moves = collections.deque()  # (time, policy, index before) of the last seconds
        self.lock = threading.RLock()  # the panel and the end of a game come from another thread
        self.closed = False
        self.lead = None       # the thread that asks for the most
        self.left, self.left_s = 0.0, self.EASE_S  # until when LEAVE counts, for how long the next time
        self.strikes = collections.deque()  # when frames were late at the ceiling
        self.loaded = -1e9     # the last time the game was loading
        self.uses = []         # cores' worth of work of the game, 10 s averages of this session
        self.heavies = collections.deque()  # (time, the speed that a heavy frame needed, how many times the usual one)
        self.others = collections.deque()  # when frames were as late, but not for the CPU
        self.push = (0.0, 0.0)  # until when the clocks have at least which speed
        self.pushed = 0.0      # since when they do
        self.cures = collections.deque()  # (time, was it the CPU's) of the frames that were late in spite of it
        self.useless, self.useless_s = 0.0, self.USELESS_S  # until when there is no push, for how long the next time
        self.slips = collections.deque()  # when the CPU was late, one for each moment
        self.restless = False
        self.common, self.common_t = None, 0.0  # share of the time in which some thread works, x its speed, while all is well
        self.short_since = None
        self.good_since = now
        self.hogged = -1e9
        self.credit = self.CREDIT_S
        self.test = None       # (since, FPS before, the lead's speed on average, its load, the GPU's)
        self.quiet, self.quiet_s, self.quiet_fps = 0.0, self.QUIET_S, 0.0
        self.turns = False     # a test showed that the CPU and the GPU take turns
        self.hinted = -1e9     # when one did last
        self.trial = None      # (until when it is tried out, the margin and the GPU's room before)
        self.eased = -1e9      # the last time the margin was eased
        self.limited = None    # since when the target is out of reach
        self.limit_s = self.LIMIT_S
        self.under = self.here = 0.0  # the last time the target was missed there, the last time there were frames
        self.freed = -1e9      # the last time it was over
        self.gpu_short = False  # it is the GPU that can't do more
        self.still_t = 0.0
        self.aside = None      # since when the clocks are the system's
        self.tight = 0.0       # at the limit: since when the threads are looked at
        self.peeked, self.peek_at, self.peek_s = False, 0.0, self.PEEK_S
        self.capped, self.cap_at, self.cap_s = 0.0, 0.0, self.CAP_S  # since when there is a cap, from when there may be one
        self.told = -1e9
        self.ease_at, self.ease_s = now + self.EASE_S, self.EASE_S
        self.pace, self.pace_t = collections.deque(maxlen=6), now
        self.guard_t = self.learn_t = now
        self.spent = {q: collections.Counter() for q in self.pols}
        self.saved = None
        margin = (learned or {}).get("margin")
        self.known = isinstance(margin, (int, float))
        self.margin = min(max(float(margin), 1.0), self.MARGIN_MAX) if self.known else 1.0
        self.turns = (learned or {}).get("turns") is True
        self.set_ceilings(ceilings, write_now=False)
        self.at = dict(self.ceil)  # until the threads are known; the game is loading anyway
        if self.LOCK:
            try:
                with open(self.MARK, "w", encoding="utf-8"):
                    pass  # so that a crash does not leave the minimum up: see free()
            except OSError as exc:
                decky.logger.warning(f"clocks mark: {exc}")
        self.write_all()

    # ---- clocks
    def speed(self, q, i):
        return self.pols[q]["freqs"][i] * self.work.per[q]

    def set_ceilings(self, ceilings, write_now=True):
        with self.lock:
            self.ceil = {q: nearest_index(p["freqs"], ceilings.get(q, p["freqs"][-1])) for q, p in self.pols.items()}
            small = self.order[0]
            self.low = {small: min(self.thrifty(small), self.ceil[small])}
            for q in self.order[1:]:
                slower = [i for i in range(len(self.pols[q]["freqs"])) if self.speed(q, i) <= self.speed(small, self.low[small])]
                self.low[q] = min(slower[-1] if slower else 0, self.ceil[q])
            self.at = {q: min(max(i, self.low[q]), self.ceil[q]) for q, i in self.at.items()} if self.aside is None else dict(self.ceil)
            if write_now:
                self.write_all()

    def thrifty(self, q):
        """The lowest clock worth using on the small cores. Odin 3, 2026-12-22, energy per cycle: 384 MHz 0.28 nJ, 748
        0.22, 1152 0.21, 1555 0.23, 2227 0.29."""
        return nearest_index(self.pols[q]["freqs"], self.pols[q]["freqs"][-1] * self.THRIFTY)

    def rung(self, q, speed):
        for i in range(self.low[q], self.ceil[q]):
            if self.speed(q, i) >= speed:
                return i
        return self.ceil[q]

    def khz(self, q):
        return self.pols[q]["freqs"][self.at[q]]

    def caps(self):
        return {str(q): self.khz(q) for q in sorted(self.pols)}

    def wanted(self, q):
        """What its files should say."""
        khz, low = self.khz(q), self.pols[q]["freqs"][0]
        return {"scaling_max_freq": khz, "scaling_min_freq": khz if self.aside is None else low} if self.LOCK else {"scaling_max_freq": khz}

    def write_one(self, q):
        if q in self.asleep:
            return
        path, want = self.pols[q]["path"], self.wanted(q)
        # the minimum may never be over the maximum
        up = want["scaling_max_freq"] > int(read(os.path.join(path, "scaling_max_freq"), "0") or 0)
        try:
            for name in sorted(want, reverse=not up):
                with open(os.path.join(path, name), "w", encoding="utf-8") as f:
                    f.write(str(want[name]))
        except OSError as exc:
            self.asleep.add(q)  # its cores are off; write_all comes when they are back
            decky.logger.info(f"cpu auto: clock of cores {sorted(self.cpus[q])} not written ({exc.strerror})")

    def write_all(self):
        with self.lock:
            if self.closed:
                return
            self.asleep.clear()
            CPU_CHANGED[0] = time.monotonic()
            for q in self.order:
                self.write_one(q)

    @classmethod
    def free(cls, policies):
        """The minimum clocks back down, as Armada's own profiles have them."""
        for p in policies:
            write(os.path.join(p["path"], "scaling_min_freq"), p["freqs"][0])
        try:
            os.unlink(cls.MARK)
        except OSError:
            pass

    def close(self):
        with self.lock:
            self.closed = True
            self.work.close()
            if self.LOCK:
                self.free([p for q, p in self.pols.items() if q not in self.asleep])

    def move(self, q, i, now):
        if i != self.at[q]:
            self.moves.append((now, q, self.at[q]))
            self.at[q] = i
            self.changed = self.moved[q] = now
            self.write_one(q)

    def full(self, now):
        for q in self.order:
            self.move(q, self.ceil[q], now)

    def keep(self, now):
        """Someone else may write the clocks while the game runs (a change of Armada's profile, the way out of standby)."""
        self.guard_t = now
        for q in self.order:
            if q not in self.asleep and any(read(os.path.join(self.pols[q]["path"], n)) != str(v) for n, v in self.wanted(q).items()):
                self.write_one(q)

    def at_ceiling(self):
        lead = self.lead
        if lead is None or lead.home not in self.at:
            return all(self.at[q] >= self.ceil[q] for q in self.order)
        return self.at[lead.home] >= self.ceil[lead.home]

    def at_top(self):
        """The CPU gives all it may, or giving all of it changed nothing."""
        return self.at_ceiling() or time.monotonic() < self.quiet

    def steady(self):
        """The clocks stand still, give or take one: a moment CoreAuto can measure in."""
        if self.busy_with_cores:
            return not self.idle_fault
        now = time.monotonic()
        while self.moves and now - self.moves[0][0] > 6:
            self.moves.popleft()
        if self.state == "base" or self.idle_fault or self.short_since is not None or self.test is not None:
            return False
        return all(abs(i - self.at[q]) <= 1 for _, q, i in self.moves)

    # ---- what is kept for the next session
    def learned_entry(self, cpu):
        entry = {"cpu": cpu, "v": 3, "margin": round(self.margin, 2), "turns": self.turns}
        if self.ref.base is not None:
            entry["p97"] = round(self.ref.base, 2)
        if self.ref.base_fps:
            entry["fps"] = round(self.ref.base_fps, 1)
        if self.gpu is not None and self.gpu.control:
            entry["room"] = round(self.gpu.room, 2)
        return entry

    def learn(self, now):
        """What the CPU and the GPU must have to spare and, only to show them, the clocks that were enough most of the
        time: the next session works out its own."""
        if now - self.learn_t < self.LEARN_S:
            return
        self.learn_t = now
        usual = {}
        for q, spent in self.spent.items():
            total, acc = sum(spent.values()), 0.0
            if total < self.LEARN_S / 2:
                return
            for i in sorted(spent):
                acc += spent[i]
                if acc >= total * 0.7:
                    break
            usual[str(q)] = self.pols[q]["freqs"][i]
        entry = self.learned_entry(usual)
        found = (usual, entry["margin"], entry.get("room"))
        if found != self.saved:
            self.saved, self.learn_t = found, now + 4 * self.LEARN_S  # after a minute, then every five
            self.on_learned(entry)

    # ---- what the threads need
    def lost(self):
        """Share of what there is to gain under which FAST_S is short: one frame and a half missing."""
        return 1 - 1.5 / (self.ref.best() * self.FAST_S)

    def measure(self, now, good, slowest, free, spare, dt):
        """The threads to serve, each with the speed it needs (`need`). `slowest`: the slowest frame of the last moment, in
        times of what it may take. `free`: hogs are served without counting."""
        asks, hogs, self.lead = [], False, None
        for t in self.work.threads.values():
            look, last, mean = t.recent(self.LOOKS_S), t.recent(0, self.moved.get(t.home, 0.0)), t.recent(self.SLOW_S)
            if look is None:
                continue
            t.load = look[0] + look[1]
            t.asks.append((now, look[2] * look[0] / max(self.WIN - look[1], 0.3)))
            while now - t.asks[0][0] > self.SLOW_S:
                t.asks.popleft()
            t.pace, t.mean_load = mean[2] * mean[0], mean[0] + mean[1]
            t.usual = spare * t.pace / max(self.FULL - mean[1], 0.3)
            t.need = max(spare * max(max(v for _, v in t.asks), t.heavy(now, t.born) / self.PEAK), t.usual)
            if last is not None and t.home in self.at:
                load, top = last[0] + last[1], self.speed(t.home, self.ceil[t.home])
                if self.at[t.home] < self.ceil[t.home]:
                    if slowest > self.BEHIND and load >= self.FULL:
                        t.rush = (now + self.RUSH_S, top)
                elif slowest > self.LATE and load >= self.ALL:
                    t.rush = (now + self.RUSH_S, top * self.LEAP)
                    if not free:
                        self.leave(now)
                self.hog(t, now, last[0] + last[1], last[2], good and spare == 1.0)
            if now < t.rush[0]:
                t.need = max(t.need, t.rush[1])
            if t.hog:
                hogs = True
                if not free and self.credit <= 0:
                    continue
            elif self.lead is None or t.need > self.lead.need:
                self.lead = t
            asks.append(t)
        if not hogs:
            self.credit = min(self.credit + dt * 0.2, self.CREDIT_S)
        elif not free:
            self.credit = max(self.credit - dt, 0.0)
        return asks

    def hog(self, t, now, load, speed, good):
        if load < self.ALL:
            if load < 0.85:
                t.full_since, t.hog = None, False
        elif t.full_since is None:
            t.full_since, t.full_speed = now, speed
        elif good and not t.hog and now >= t.needed_until and now - t.full_since >= self.HOG_S:
            # a faster clock did not give it any rest, or there is none and it never rests at all
            most = max(self.speed(q, self.ceil[q]) for q in self.options(t))
            work, queued, _ = t.recent(self.HOG_S)
            if speed >= t.full_speed * 1.2 or work + queued >= 0.985 and self.speed(t.home, self.at[t.home]) >= most:
                t.hog, self.hogged = True, now
                decky.logger.info(f"cpu auto: thread {t.tid} takes all it gets with the frames on time: not waiting for it")

    def leave(self, now):
        """Late at the ceiling of the smaller cores."""
        if now >= self.left:
            self.left, self.left_s = now + self.left_s, min(self.left_s * 2, self.EASE_MAX_S)

    def options(self, t):
        """The kinds of cores this thread may use, the smallest first."""
        return [q for q in self.order if self.cpus[q] & t.allowed] or self.order

    def beyond(self, t, can, best):
        """The CPU and the GPU take turns: the time that these cores can't save is missing from every frame. The next ones that
        are much faster, then. (8 Gen 2, 2026-12-23: the test ran on the mid cores and brought 22.7 FPS back to 29.9; on the
        small ones, three times as slow, it was lost again. In an 8 Elite they are alike, and it stays where it is.)"""
        top = self.speed(best, self.ceil[best])
        if t.usual * self.margin <= top * self.SLACK:
            return best
        return next((q for q in can if self.speed(q, self.ceil[q]) >= top * self.LEAP), best)

    def place(self, now, asks):
        """{policy: speed} that serves them all, each on the smallest cores that are fast enough."""
        out = dict.fromkeys(self.order, 0.0)
        stay, (heavy, times) = self.LEAVE if now < self.left else self.STAY, self.heavy(now)
        for t in asks:
            can = self.options(t)
            best = next((q for q in can if self.speed(q, self.ceil[q]) * stay >= t.need), None)
            if best is None:
                best = max(can, key=lambda q: self.speed(q, self.ceil[q]))
            if self.margin > 1.0 and self.lead is not None and t.usual >= self.lead.usual * self.CHAIN:
                best = self.beyond(t, can, best)
            # none of this is a reason to go to bigger cores: a little faster there is twice the energy. A heavy frame counts
            # as so much work or so many times the usual, whichever is less: the scene may have been another one
            wide = max(t.usual * self.margin, min(heavy, t.usual * times))
            need = max(t.need, min(wide, self.speed(best, self.ceil[best])))
            out[best] = max(out[best], need)
            if t.home == best or t.home not in out:
                continue
            # it runs somewhere else. On smaller cores: those have to do until the scheduler moves it. On bigger ones: it
            # should come over by itself, and gets its clock there only when it does not
            if self.order.index(t.home) < self.order.index(best) or t.full_since and now - t.full_since > 0.5:
                out[t.home] = max(out[t.home], need)
        if self.margin > 1.0 and self.lead is not None:
            most = max(out.values())
            for t in asks:
                if t.home in out and out[t.home] and t.usual >= self.lead.usual * self.CHAIN:
                    out[t.home] = max(out[t.home], min(most, self.speed(t.home, self.ceil[t.home])))
        while self.slips and now - self.slips[0] > self.HEAVY_S:
            self.slips.popleft()
        self.restless = len(self.slips) > self.FEW if self.restless else len(self.slips) >= self.MANY
        if self.restless:
            for q in {self.options(t)[0] for t in asks}:  # never the bigger ones without need: the work would stay there
                out[q] = max(out[q], min(self.speed(q, self.low[q]) * self.EDGE, self.speed(q, self.ceil[q])))
        if now < self.push[0]:
            for q in {t.home for t in asks} & set(out):
                out[q] = max(out[q], min(self.push[1], self.speed(q, self.ceil[q])))
            if self.BESIDE and self.order[0] in {t.home for t in asks}:  # the work that spills over to the bigger ones
                for q in self.order[1:]:
                    out[q] = max(out[q], min(out[self.order[0]], self.speed(self.order[0], self.ceil[self.order[0]])) * self.BESIDE)
        return out

    def follow(self, now, speeds):
        for q in self.order:
            if self.BIG and q != self.order[0]:
                speeds[q] = max(speeds[q], self.speed(self.order[0], self.at[self.order[0]]) * self.BIG)
            want, at = self.rung(q, speeds[q]), self.at[q]
            if want > at:
                if self.speed(q, at) * self.SLACK < speeds[q]:
                    self.move(q, want, now)
            elif want < at and now - self.begun >= self.SLOW_S:
                if not self.known and now - self.begun < self.FIRST_S:
                    # a game whose CPU and GPU take turns then shows it while little is missing
                    if now - self.moved.get(q, 0.0) < self.FIRST_STEP_S:
                        continue
                    want = at - 1
                self.move(q, want, now)

    # ---- frames
    def judge(self, now, goal, loading, fed, gpu_auto):
        """Whose doing each slow frame was, and the work in those that were the CPU's. Those are not held against the GPU."""
        may, late = 1000 / goal, 1000 * self.LATE / goal
        if loading:
            self.forget(now)
        for t, ms in self.ref.probe.since(self.judged):
            self.judged = self.ref.sorted_to = t
            if ms < may * self.LONG or fed:
                continue
            # what is slow on the screen was slow in the thread up to two frames before
            ends = [t * 1000 - k * may / 2 for k in range(4)]
            share, thread, end = max((self.work.busiest(e - ms, e) + (e,) for e in ends), key=lambda x: x[0])
            speed, over, ours, turns = 0.0, ms - may, False, None
            pushed = self.pushed <= t - ms / 1000 and t <= self.push[0]
            if thread is not None and share > 0:
                # it worked from end to end, or for half of the delay longer than two frames' usual work in such a stretch
                speed = thread.done(end - ms, end) / (share * ms)
                use = thread.pace * may / speed
                ours = share >= self.GUILTY or share * ms - use - min(over, use) >= over / 2
            if not loading and ms >= may * self.BEHIND:
                turns = (share, speed) if ours else max((self.turned(e - ms, e, may) for e in ends))
                if turns[0]:
                    ours = True
                    self.rise(now, ms, may, *turns)
            stall, gpu_ms = ms >= may * self.STALL, gpu_auto.spent(t - ms / 1000, t) if gpu_auto is not None else ms
            waited = loading or stall and gpu_ms < ms * 0.6
            if turns and not stall and t - self.loaded >= self.LOAD_S:
                if pushed:
                    self.cure(now, t, ours)
                if turns[0] and now >= self.useless and (not self.slips or t - self.slips[-1] > 1):
                    self.slips.append(t)
            # not the GPU's: nobody worked for longer than a frame (a wait for the disk), or a stall that it did not work
            # through. One clock less makes no frame that much longer
            if ours or waited or ms >= late and ms * (1 - share) - gpu_ms > may:
                self.ref.excuse(t, ms, ms >= late)
            if waited and gpu_auto is not None:
                gpu_auto.forget(t)
            if stall:
                self.forget(t)
            if not ours and ms >= may * (self.READY or self.LATE) and not loading and t - self.loaded >= self.LOAD_S:
                self.others.append(t)
            if not ours or loading or t - self.loaded < self.LOAD_S or thread.home not in self.at or not thread.pace:
                continue
            if turns and turns[1] != speed:
                continue  # not one thread's work: no telling which one to keep some speed for
            if self.READY:  # the speed at which its work would have been done in time; the rest of it no clock shortens
                need = speed * share * ms / max(may * self.READY - ms * (1 - share), may * 0.3)
            else:
                need = speed * over / (late - may)  # the speed at which the delay would have been short enough
            top = max(self.speed(q, self.ceil[q]) for q in self.options(thread))
            most = self.speed(thread.home, self.ceil[thread.home])
            if ms >= late and self.at[thread.home] >= self.ceil[thread.home] and top > most * self.SLACK and (
                    not self.strikes or t - self.strikes[-1] > 1):
                self.strikes.append(t)  # bigger cores would have shortened it, if not enough
            if need > top * 1.1:
                continue
            if self.heavies and t - self.heavies[-1][0] < 1:  # the same moment
                need = max(need, self.heavies.pop()[1])
            self.heavies.append((t, need, need * self.FULL / thread.pace))
        while self.strikes and now - self.strikes[0] > self.STRIKE_S:
            self.strikes.popleft()
        if len(self.strikes) >= self.STRIKES:
            self.strikes.clear()
            self.leave(now)

    def turned(self, a, b, may):
        """(share of the time from `a` to `b` (ms) in which some thread worked, their speed) when that is more than usual by at
        least half of the delay, else (0, 0)."""
        share, speed = self.work.together(a, b)
        if share < self.TOGETHER or not speed or self.common is None:
            return 0.0, 0.0
        return (share, speed) if (share - self.common / speed) * (b - a) >= (b - a - may) / 2 else (0.0, 0.0)

    def rise(self, now, ms, may, share, speed):
        """A frame took `ms`, not `may`, and the CPU worked for `share` of it."""
        if now < self.useless:
            return
        if now >= self.push[0]:
            self.pushed = now
        need = speed * share * ms / max(may - ms * (1 - share), may * 0.3)
        self.push = (now + self.PUSH_S, max(need, self.push[1]) if now < self.push[0] else need)

    def cure(self, now, t, ours):
        """A frame was late with the clocks pushed up."""
        self.cures.append((t, ours))
        while t - self.cures[0][0] > self.HEAVY_S or len(self.cures) > self.CURES:
            self.cures.popleft()
        if len(self.cures) < self.CURES:
            return
        if sum(x for _, x in self.cures) * 2 >= self.CURES:
            self.useless_s = self.USELESS_S
            return
        decky.logger.info(f"cpu auto: frames are late with a faster CPU too, and not for it: none of that for {self.useless_s:.0f} s")
        self.push, self.useless, self.useless_s = (0.0, 0.0), now + self.useless_s, min(self.useless_s * 2, self.USELESS_MAX_S)
        self.cures.clear()
        self.slips.clear()

    def forget(self, t):
        """The game is loading: the heavy frames around it are not the scene's."""
        self.loaded = max(self.loaded, t)
        while self.heavies and t - self.heavies[-1][0] < self.LOAD_S:
            self.heavies.pop()

    def heavy(self, now):
        """(speed, times the usual work) that would have all but one heavy frame a minute ready in time."""
        while self.heavies and now - self.heavies[0][0] > self.HEAVY_S:
            self.heavies.popleft()
        while self.others and now - self.others[0] > self.HEAVY_S:
            self.others.popleft()
        spared = 1 + int(min(now - self.started, self.HEAVY_S) / 60 * self.SPARED + len(self.others) * self.OTHERS)
        if len(self.heavies) <= spared:
            return 0.0, 0.0
        return sorted(self.heavies, key=lambda x: x[1], reverse=True)[spared][1:]

    def widen(self, now, why):
        before, self.margin = self.margin, min(self.margin * self.STEP, self.MARGIN_MAX)
        self.eased = -1e9
        self.ease_at, self.ease_s = now + self.ease_s, min(self.ease_s * 2, self.EASE_MAX_S)
        decky.logger.info(f"cpu auto: {why}, margin {before:.2f} -> {self.margin:.2f} for {self.ease_at - now:.0f} s")

    def ease(self, now, gpu_auto):
        if self.margin <= 1.0 or now < self.ease_at or gpu_auto is not None and gpu_auto.check is not None:
            return
        if self.turns and gpu_auto is not None and gpu_auto.dear():
            return  # the GPU first: the same time costs more there
        self.margin = max(self.margin / self.STEP, 1.0)
        self.eased, self.ease_at = now, now + self.WATCH_S
        if self.margin == 1.0:
            self.ease_s = self.EASE_S
        if gpu_auto is not None:
            gpu_auto.hold = self.ease_at  # one at a time, or there is no telling which one it was

    def short(self, now, goal, fps, loading, fed, gpu_auto):
        """The frames are short of the goal: whose turn is it to do something? `fed`: the GPU gives all it may."""
        if self.short_since is None:
            self.short_since = now
        self.good_since = now
        if loading:
            return
        lead, waited = self.lead, now - self.short_since >= (self.SHORT_S if now - self.freed > self.AGO_S else 0.2)
        if fed or lead is not None and lead.home in self.at and self.at_ceiling() and lead.load >= self.FULL:
            if waited:
                self.limit(now, gpu_auto)  # one of them gives all it may
            return
        if lead is not None and lead.home in self.at and not self.at_ceiling() and (
                lead.need > self.speed(lead.home, self.at[lead.home]) * self.SLACK):
            return  # its clock is on the way up already
        if gpu_auto is not None and gpu_auto.control:
            if gpu_auto.load(0.4) >= 0.93 and gpu_auto.idx < gpu_auto.top:
                return  # GpuAuto raises it
            if gpu_auto.check is not None:
                gpu_auto.blamed = True  # its last step down is still being judged: that was it
                return
        if now - self.eased < self.WATCH_S:
            self.widen(now, "eased too far")
            return
        hogs = [t for t in self.work.threads.values() if t.hog]
        if hogs and (now - self.hogged < 3 or self.credit <= 0):  # one of those left out is what the frames wait for
            self.hogged = -1e9
            for t in hogs:
                t.hog, t.full_since, t.needed_until, t.needed_s = False, None, now + t.needed_s, min(t.needed_s * 2, self.EASE_MAX_S)
            return
        if now < self.quiet and fps > self.quiet_fps * 0.97 or not waited:
            return
        if self.turns and gpu_auto is not None and gpu_auto.control and self.at_ceiling() and gpu_auto.idx < gpu_auto.top and (
                now - self.freed > self.AGO_S):
            # they take turns, the CPU already gives all it may
            self.short_since = now
            gpu_auto.tighten(gpu_auto.load(1.0) * fps / goal * 0.97, now)
            decky.logger.info(f"cpu auto: {fps:.1f} FPS with the CPU at its ceiling, GPU up to {gpu_auto.room * 100:.0f} % busy")
            return
        self.begin(now, fps, gpu_auto)

    def begin(self, now, fps, gpu_auto):
        """Everything at full clocks for TEST_S: does that give more frames?"""
        lead = self.lead
        self.test = (now, fps) + ((lead.pace, lead.load) if lead is not None else (0.0, 0.0)) + (
            gpu_auto.load(1.0) if gpu_auto is not None else 0.0,)
        self.full(now)
        if gpu_auto is not None:
            gpu_auto.fps_floor = gpu_auto.freqs[-1]

    def finish(self, now, goal, gpu_auto):
        """The end of the test at full clocks."""
        since, before, pace, load, busy = self.test
        frames = self.ref.probe.window(self.TEST_S - 0.6)
        after = frame_stats(frames)[0] if len(frames) >= 3 else 0.0
        self.test = self.short_since = None
        if gpu_auto is not None:
            gpu_auto.fps_floor, gpu_auto.direct = 0, True
        if after and (after < goal * 0.985 or after > goal * 1.03):
            self.uncap(now)  # not even that, or more than that
            if after < self.target * self.HELD:
                self.limit(now, gpu_auto)
        lead = self.lead
        if before < goal * 0.985 and after >= min(goal * 0.985, before + 0.4 * (goal - before)) and after > before * 1.02 and (
                lead is not None and pace):
            calm = since - self.loaded
            if calm < self.LOAD_S:
                self.quiet, self.quiet_fps = now + self.LOAD_S, after
                decky.logger.info(f"cpu auto: {before:.1f} -> {after:.1f} FPS at full clocks, next to a load: that was it")
                return
            sure, self.hinted = self.turns or calm >= self.CALM_S or now - self.hinted < self.AGAIN_S, now
            self.trial = None if sure else (now + self.PROOF_S, self.margin, gpu_auto.room if gpu_auto is not None else None)
            top = self.speed(lead.home, self.ceil[lead.home]) if lead.home in self.at else pace
            had, self.margin = self.margin, min(max(top * self.FULL / pace, self.margin), self.MARGIN_MAX)
            self.eased, self.ease_at = -1e9, max(self.ease_at, now + self.EASE_S)
            self.ease_s = max(self.ease_s, 2 * self.EASE_S)
            self.quiet_s, self.turns = self.QUIET_S, sure
            room = 1.0
            if gpu_auto is not None and gpu_auto.control:
                # of a frame's time the CPU takes its part, at its ceiling now, and something else (an NPU) what neither was
                # busy in; the GPU may have the rest
                room = 0.97 - goal / before * (pace / top + max(1 - load - busy, 0))
                gpu_auto.allow(room, now)
            decky.logger.info(f"cpu auto: {before:.1f} -> {after:.1f} FPS at full clocks: they {'' if sure else 'may '}take turns, "
                              f"margin {self.margin:.2f}, GPU up to {max(room, 0) * 100:.0f} % busy")
            if self.limited is None and self.margin <= had * 1.03:
                self.uncap(now)  # that much it had already: nothing less than full clocks does here
                self.limit(now, gpu_auto)
            return
        if self.limited is not None or after > goal * 1.03:
            return
        self.quiet, self.quiet_s = now + self.quiet_s, min(self.quiet_s * 2, self.QUIET_MAX_S)
        self.quiet_fps = after
        decky.logger.info(f"cpu auto: {before:.1f} -> {after:.1f} FPS at full clocks: not the clocks, "
                          f"next look in {self.quiet - now:.0f} s")

    # ---- a target out of reach
    def limit(self, now, gpu_auto):
        """Everything up until the target is held again."""
        away = now - self.freed
        self.limit_s = min(self.limit_s * 2, self.LIMIT_MAX_S) if away < self.SOON_S else self.LIMIT_S if away > self.AGO_S else self.limit_s
        self.limited = self.tight = self.under = self.here = self.still_t = now
        self.short_since, self.peeked, self.peek_at, self.peek_s = None, False, 0.0, self.PEEK_S
        self.gpu_short = gpu_auto is not None and gpu_auto.full()
        if now - self.told > 300:
            self.told = now
            decky.logger.info(f"cpu auto: {self.fps:.1f} of {self.target} FPS: full clocks until they are held")

    def at_limit(self, now, absent, gpu_auto):
        """Is it still out of reach, and what is short?"""
        if absent:  # paused, or loading without a picture
            self.under = now
            if now - self.here > self.SOON_S:
                self.lift(now, gpu_auto)
            return
        self.here, fps = now, frame_stats(self.ref.probe.window(self.LONG_S))[0]
        if fps < self.target * self.HELD:
            self.under = now
        elif now - self.under >= self.limit_s:
            self.lift(now, gpu_auto)
            return
        self.gpu_short = gpu_auto is not None and gpu_auto.full(least=0.93 if self.gpu_short else 0.965)
        still = False
        if now - self.still_t >= 1.0:
            self.still_t, self.ref.base_fps = now, min(fps, float(self.target))
            still = not self.gpu_short and now >= max(self.limited + self.ref.STILL_S, self.cap_at) and self.unmoved() is not None
        if self.aside is not None:
            if self.gpu_short or still and now >= self.peek_at:
                self.peeked = not self.gpu_short
                self.take(now, gpu_auto)
        elif not self.gpu_short and now - self.tight >= self.TIGHT_S:
            lead, rate = self.lead, self.unmoved() if now >= max(self.limited + self.ref.STILL_S, self.cap_at) else None
            if rate is not None and not (lead is not None and lead.home in self.at and self.at_ceiling() and lead.mean_load >= self.FULL):
                self.lift(now, gpu_auto)
                self.ref.cap = self.ref.base_fps = self.quiet_fps = rate
                self.capped, self.quiet, self.quiet_s = now, now + self.QUIET_S, 2 * self.QUIET_S
                decky.logger.info(f"cpu auto: the game stays at {rate:.1f} FPS by itself")
                return
            if self.peeked:
                self.peeked, self.peek_at, self.peek_s = False, now + self.peek_s, min(self.peek_s * 2, self.PEEK_MAX_S)
            self.stand_aside(now, gpu_auto)
        if self.aside is None and gpu_auto is not None and gpu_auto.control:
            gpu_auto.fps_floor, gpu_auto.hold = gpu_auto.freqs[-1], now + 0.5

    def unmoved(self):
        """The rate at which the frames stand still, None when they don't, or when that is the target after all."""
        rate = self.ref.still()
        return rate if rate is not None and rate < self.target * 0.95 else None

    def stand_aside(self, now, gpu_auto):
        """The clocks are the system's own, under the same ceilings, and the threads are left alone."""
        self.aside = now
        self.full(now)
        self.write_all()
        self.work.close()
        self.lead = None
        if gpu_auto is not None:
            gpu_auto.aside, gpu_auto.fps_floor = True, 0

    def take(self, now, gpu_auto):
        """The clocks are set here again, all of them up, until the threads are known."""
        self.known = self.known or now - self.begun >= self.FIRST_S
        self.aside, self.tight = None, now
        self.begun = self.judged = self.ref.sorted_to = now
        self.work.t = self.work.picked = 0.0
        self.write_all()
        if gpu_auto is not None:
            gpu_auto.aside, gpu_auto.fps_floor, gpu_auto.hold = False, gpu_auto.freqs[-1], now + 0.5

    def lift(self, now, gpu_auto):
        if self.aside is not None:
            self.take(now, gpu_auto)
        self.limited, self.freed, self.quiet, self.gpu_short = None, now, 0.0, False
        self.ref.base_fps = float(self.target)
        if gpu_auto is not None:
            gpu_auto.fps_floor = 0

    def uncap(self, now):
        """The game is not at a limit of its own, or not any more."""
        if not self.ref.cap:
            return
        if now - self.capped < self.AGO_S:
            self.cap_at, self.cap_s = now + self.cap_s, min(self.cap_s * 2, self.CAP_MAX_S)
        else:
            self.cap_at, self.cap_s = now, self.CAP_S
        self.ref.cap, self.ref.base_fps = None, float(self.target)

    # ---- the loop
    def step(self, probe, gpu_auto):
        with self.lock:
            if not self.closed:
                self.look(probe, gpu_auto)

    def look(self, probe, gpu_auto):
        now = time.monotonic()
        dt, self.t = min(now - self.t, 1.0), now
        self.gpu = gpu_auto
        goal = self.ref.goal()
        probe.late_ms = 1250 / goal if self.aside is None else 0.0
        frames = probe.window(1.0)
        self.fps = frame_stats(frames)[0]
        absent = self.idle_fault = len(frames) < goal * 0.4  # loading without a picture, paused
        if self.aside is not None:
            self.state, self.judged, self.ref.sorted_to = "limit", now, now
            self.at_limit(now, absent, gpu_auto)
            if now - self.guard_t >= 2:
                self.keep(now)
            return
        self.work.update(now, 1000.0 / goal)
        if self.ref.base is None or not self.work.ready or self.busy_with_cores:
            self.begun = self.judged = self.ref.sorted_to = now
            self.short_since = None
            return  # first the pacing at full clocks; and CoreAuto compares at clocks that stand still
        usual, work = (gpu_auto.typical_work(), gpu_auto.work(1.0)) if gpu_auto is not None else (0.0, None)
        # a load draws next to nothing, or less than usual while the game keeps far more cores busy than usual
        loading = absent or bool(usual) and work is not None and work < usual * (self.DRAWS if self.crowded() else 0.35)
        fed = gpu_auto is not None and gpu_auto.full()
        self.judge(now, goal, loading, fed, gpu_auto)
        if self.test is not None:
            if now - self.test[0] >= self.TEST_S:
                self.finish(now, self.ref.best(), gpu_auto)
            return
        if self.trial is not None and now >= self.trial[0] and (gpu_auto is None or gpu_auto.check is None):
            _, self.margin, room = self.trial
            self.trial = None
            if gpu_auto is not None:
                gpu_auto.back(room)
        wait, may = probe.pending(), 1000 / goal
        slowest = max([ms for _, ms in probe.since(now - 0.25)] + [wait]) * goal / 1000
        if not loading and not fed and may * self.BEHIND <= wait < 1000:  # a late one on its way
            share, speed = self.turned(now * 1000 - wait, now * 1000, may)
            if share:
                self.rise(now, wait, may, share, speed)
        elif slowest <= self.LONG and not loading and now - self.common_t >= 1.0:
            share, speed = self.work.together((now - self.LOOKS_S) * 1000, now * 1000)
            self.common_t = now
            self.common = share * speed if self.common is None else self.common + (share * speed - self.common) * 0.1
        if self.ref.cap and self.fps > self.ref.cap * 1.04:
            self.uncap(now)
        best = self.ref.best()
        # frames on time: a thread that is busy all the same is not what they wait for. Under the target that can only be said when it
        # is the GPU that can't do more: else it may be this very thread
        asks = self.measure(now, self.fps >= (goal if fed or self.gpu_short else self.target) * 0.985, slowest,
                            loading or usual is None, self.ref.spare(), dt)
        fps, steady = self.ref.usual_fps(self.FAST_S), self.ref.usual_fps(self.LONG_S)
        if self.limited is not None:
            self.at_limit(now, absent, gpu_auto)
        elif not absent and fps is not None and (fps < best * self.lost() or steady < best * 0.975):
            self.short(now, best, min(fps, steady), loading, fed, gpu_auto)
        else:
            self.short_since = None
            self.ease(now, gpu_auto)
            if self.ref.cap:
                if now >= self.quiet and not absent and not loading and fps is not None and (gpu_auto is None or gpu_auto.check is None):
                    self.begin(now, fps, gpu_auto)  # is that still all there is?
            elif now - self.good_since > 60 and self.quiet_s > self.QUIET_S:
                self.good_since, self.quiet_s = now, max(self.quiet_s / 2, self.QUIET_S)
        if self.test is None:
            if self.limited is None or self.gpu_short or absent:
                self.follow(now, self.place(now, asks))
            else:
                self.full(now)
        self.state = ("limit" if self.limited is not None else
                      "recover" if self.short_since is not None or self.test is not None else
                      "down" if now - self.changed < 2.5 else "hold")
        if not loading:
            for q, i in self.at.items():
                self.spent[q][i] += dt
            self.learn(now)
        if now - self.guard_t >= 2:
            self.keep(now)
        if now - self.pace_t >= 10:
            used = self.meter.used(10) if self.meter is not None else None
            if used is not None:
                self.uses = self.uses[-359:] + [used]
            self.keep_reference(now, goal, fed, gpu_auto)

    def crowded(self):
        """The game keeps far more cores busy than in a normal moment of this session."""
        used = self.meter.used(1.5) if len(self.uses) >= 3 else None
        return used is not None and used > percentile(self.uses, 0.5) * self.CROWD

    def keep_reference(self, now, goal, fed, gpu_auto):
        """What the GPU's steps are judged against, brought up to date."""
        self.pace_t = now
        self.broken = self.work.blind()
        if self.limited is not None:
            return
        stats, paced = self.ref.stats(8.0), self.ref.stats(8.0, gpu=True)
        if stats is None or paced is None:
            return
        lead = self.lead
        if self.ref.base_fps and stats[0] > self.ref.base_fps * 1.03:
            self.ref.base_fps = min(stats[0], float(self.target))  # it does better than thought
        if fed or lead is not None and lead.load >= self.FULL and self.at_ceiling():
            return
        busy = gpu_auto.load(self.FAST_S) if gpu_auto is not None else 0.0
        if stats[0] >= goal * 0.985 and paced[1] > self.ref.limit() and busy < 0.85 and (lead is None or lead.load < 0.85):
            decky.logger.info(f"frame pacing reference {self.ref.base:.1f} -> {paced[1]:.1f} ms")
            self.ref.base = paced[1]
        self.pace.append(paced[1])
        if len(self.pace) == self.pace.maxlen:
            self.ref.tighten(statistics.median(self.pace))


class CoreAuto:
    """Turns off cores the game does not use well, only when that is measured to help.

    Speed first: some games run worse the more cores they are given (Dead Space 2). When the game stays under the
    target with the CPU at its ceilings and a GPU that is not busy, it is tried on the big cores alone and on the big
    ones plus two small ones, each between two measures with every core. The best is kept if it gives SPEED_MIN more
    FPS, and again when repeated.

    Then power, for the games that do hold their target.

    Fewer cores is not less power by itself: the work left runs on fewer cores at higher clocks (2026-12-21,
    synthetic 30 FPS game: 8 -> 4 cores +0.2 W at a medium and at a heavy load, nothing gained at a light one). It pays
    for games whose spare threads spin while they wait. So once the clocks are settled, PAIRS times: cores on for
    SETTLE_S + MEASURE_S, off for as long, comparing the whole device's power. They stay off only if every condition
    holds: less power by MIN_SAVE and by twice the noise, the same FPS and pacing, the same GPU work.

    One test sees one place of the game, so each gives a vote: another AGAIN_S later, a third if the two disagree,
    and one more the next time the game is started. Then it is settled (a tie leaves the cores on) and saved with the
    learned clocks. A slip with the cores off turns them on for good."""
    FIRST_S = 300.0      # no power test before: it judged Judgment's title menu (2026-12-21)
    WAIT_S = 20.0
    SETTLE_S = 3.0
    MEASURE_S = 9.0
    PAIRS = 4
    MIN_SAVE = 0.015
    MIN_KEEP = 4
    RETRY_S = 180.0
    TRIES = 5
    AGAIN_S = 300.0      # between two power tests
    MAX_VOTES = 4
    SLOW_S = 30.0        # under the target for this long before the speed test: longer than most loading screens
    SPEED_SETTLE_S = 2.0
    SPEED_S = 5.0
    SPEED_MIN = 1.06
    SPEED_AGAIN_S = 240.0

    def __init__(self, cores, meter, fps_auto, base_off, policies, learned, on_result, run=0):
        self.cores = cores
        self.meter = meter
        self.fps = fps_auto
        self.base = set(base_off)  # turned off by hand: stay off, not part of the test
        self.policies = policies
        self.on_result = on_result
        self.off = set()
        self.state = "wait"  # wait, test, on (cores off), no (all on)
        self.saved = None
        self.born = self.t0 = time.monotonic()
        self.rechecked = False
        self.phase = 0
        self.samples = []
        self.rounds = []
        self.tries = 0
        self.cand = []
        self.speed = None      # [FPS before, FPS after] when the cores are off for speed, False: tried, no gain
        self.slow_since = None
        self.speed_at = 0.0    # not before this time
        self.speed_tries = 0
        self.sets = []
        self.results = []      # speed test: [cores off, fps, p97]
        self.run = run         # which start of the game this is
        self.votes = []        # power tests: {"off", "saves", "run"}
        self.slow_no = []      # the starts in which no core set was faster
        self.veto = False      # it slipped with the cores off
        self.quit = False      # no more power tests in this start
        self.next_at = 0.0     # no power test before
        if isinstance(learned, dict):
            self.load(learned)
        self.settle()

    def load(self, learned):
        off = [c for c in learned.get("off") or [] if isinstance(c, int)]
        speed = learned.get("speed")
        self.slow_no = [r for r in learned.get("slow_no") or [] if isinstance(r, int)]
        self.veto = learned.get("veto") is True
        self.votes = [{"off": [c for c in v.get("off") or [] if isinstance(c, int)], "saves": v.get("saves"),
                       "run": v.get("run")} for v in learned.get("votes") or [] if isinstance(v, dict)]
        if "votes" not in learned:  # saved before there were votes: one verdict, from another start
            if speed is False:
                self.slow_no, speed = [-1], None
            if not speed and learned.get("power") is not False:
                self.votes = [{"off": off, "saves": learned.get("saves"), "run": -1}]
        self.speed = speed or (False if len(set(self.slow_no)) >= 2 else None)
        if self.speed:
            self.off = set(off)

    def more(self):
        """Is another power test due, now or later?"""
        if self.veto or self.quit or self.speed or len(self.votes) >= self.MAX_VOTES:
            return False
        runs = {v["run"] for v in self.votes}
        if runs and self.run not in runs and len(runs) < 2:
            return True
        yes = sum(1 for v in self.votes if v["off"])
        return max(yes, len(self.votes) - yes) < 2 and len(self.votes) < 3

    def settle(self):
        """State and cores off from what is known so far."""
        if not self.speed:
            yes = [v for v in self.votes if v["off"]]
            self.off, self.saved = set(), None
            if not self.veto and len(yes) * 2 > len(self.votes):
                self.off = set.intersection(*(set(v["off"]) for v in yes))
                if len(self.off) < 2:
                    self.off = set()
                else:
                    self.saved = yes[-1]["saves"]
        self.state = "on" if self.off else ("wait" if self.more() else "no")

    def save(self):
        self.on_result({"off": sorted(self.off), "saves": self.saved, "speed": self.speed, "votes": self.votes,
                        "slow_no": self.slow_no, "veto": self.veto})

    def candidates(self):
        """The smallest cores above what the game's work needs, two at least."""
        used = self.meter.used(8.0)
        if used is None:
            return None
        order = sorted(self.policies, key=lambda p: p["freqs"][-1])
        on = [c for c in Cores.present() if c not in self.base]
        small = [c for c in parse_cpus(order[0]["cpus"]) if c in on and c != 0]
        keep = max(self.MIN_KEEP, int(used / 0.6) + 2)
        n = min(len(on) - keep, len(small) - 1)
        return sorted(small)[-n:] if n >= 2 else []

    def done(self, why):
        """A test ended: back to what is known."""
        now = time.monotonic()
        self.t0 = now
        self.fps.busy_with_cores = False
        self.settle()
        self.save()
        later = f" (test {len(self.votes)}, more to come)" if self.votes and self.more() else ""
        decky.logger.info(f"core auto: {why}{later}")

    def vote(self, off, why, saved=None):
        self.votes.append({"off": sorted(off), "saves": saved, "run": self.run})
        self.tries = 0
        self.next_at = time.monotonic() + self.AGAIN_S
        self.done(why)

    def abort(self, why):
        self.tries += 1
        if self.tries >= self.TRIES:
            self.quit = True  # counted as a no, or a restless game would be tested at every start
            self.vote((), why + ", giving up")
            return
        self.next_at = time.monotonic() + self.RETRY_S
        self.done(why + ", again later")

    def step(self, gpu_auto):
        """Once a second. Returns the cores that should be off now besides the ones turned off by hand."""
        now = time.monotonic()
        steady = self.fps.steady()
        if self.state == "speed":
            return self.speed_test(now)
        if self.state == "on" and self.speed:
            # every core on is what made it slow. Slow again: the verdict may be a menu's, measure it here once
            if not self.rechecked and now - self.born >= self.FIRST_S and self.is_slow(now, gpu_auto):
                self.rechecked = True
                self.start_speed(now)
                return set()
            return self.off
        if self.speed is None and self.run not in self.slow_no and self.state != "test" and self.is_slow(now, gpu_auto):
            self.start_speed(now)
            return set()
        if self.state == "test":
            return self.test(now, steady, gpu_auto)
        if self.state == "on":
            fps = self.fps.ref.fps(4.0)
            if fps is not None and not self.fps.idle_fault and fps < self.fps.ref.goal() * self.fps.lost():
                self.veto = True
                text = f"{fps:.1f} FPS with cores {sorted(self.off)} off: turned on again"
                self.done(text)
                return self.off
        if not self.more():
            return self.off
        if not steady or (gpu_auto is not None and gpu_auto.control and gpu_auto.stable_for() < 5):
            self.t0 = max(self.t0, now)
        elif now - self.t0 >= self.WAIT_S and now >= self.next_at and now - self.born >= self.FIRST_S:
            cand = self.candidates()
            if cand is None or power_w() is None:
                self.t0 = now
            elif not cand:
                self.vote((), f"the game uses {self.meter.used(8.0):.1f} cores, all are needed")
            else:
                decky.logger.info(f"core auto: testing without cores {cand} ({self.meter.used(8.0):.1f} in use)")
                self.cand, self.state, self.phase = cand, "test", 0
                self.rounds, self.samples, self.t0 = [], [], now
                self.fps.busy_with_cores = True
                return set()
        return self.off

    # ---- speed
    def is_slow(self, now, gpu_auto):
        """Under the target although every core had its full clocks (then the goal is what the game does, lower than the
        target), with a GPU that waits for the CPU."""
        fps = self.fps.ref.fps(4.0)
        busy = sum(b for _, b in gpu_auto.hist) / len(gpu_auto.hist) if gpu_auto is not None and gpu_auto.hist else 1.0
        slow = (fps is not None and fps < self.fps.target * 0.93 and now >= self.speed_at
                and (self.fps.at_top() or self.fps.ref.goal() < self.fps.target * 0.95) and not self.fps.idle_fault
                and busy < 0.88)
        if not slow:
            self.slow_since = None
            return False
        self.slow_since = self.slow_since or now
        return now - self.slow_since >= self.SLOW_S

    def speed_sets(self):
        """Cores to try without: all but the big ones, then all but those and two small ones."""
        order = sorted(self.policies, key=lambda p: p["freqs"][-1])
        big = [c for c in parse_cpus(order[-1]["cpus"]) if c not in self.base]
        rest = [c for c in Cores.present() if c not in big and c not in self.base]
        if len(order) < 2 or len(big) < 2 or len(rest) < 2:
            return []
        return [set(rest)] + ([set(rest[2:])] if len(rest) > 2 else [])

    def start_speed(self, now):
        sets = self.speed_sets()
        if not sets:
            self.speed = False
            return
        self.sets = [set()] + [x for c in sets for x in (c, set())]
        self.results = []
        self.state, self.phase, self.t0 = "speed", 0, now
        self.cand = sorted(sets[0])
        self.fps.busy_with_cores = True
        self.fps.full(now)
        decky.logger.info(f"core auto: {self.fps.fps:.1f} FPS of {self.fps.target} with all cores at full clocks: "
                          f"trying without {[sorted(c) for c in sets]}")

    def speed_test(self, now):
        if now - self.t0 >= self.SPEED_SETTLE_S + self.SPEED_S:
            frames = self.fps.ref.probe.window(self.SPEED_S)
            if len(frames) < 10:
                self.speed_at = now + self.SPEED_AGAIN_S
                self.done("no frames during the speed test")
                return self.off
            self.results.append((self.sets[self.phase],) + frame_stats(frames))
            self.phase, self.t0 = self.phase + 1, now
            if self.phase == len(self.sets):
                best, _ = self.best()
                if best and len(self.sets) < 7:
                    self.sets += [best, set()]  # once more, to be sure
                else:
                    return self.speed_verdict()
            self.cand = sorted(self.sets[self.phase])
        return set(self.sets[self.phase])

    def best(self):
        """(cores off, gain) of the set that won every time it was tried, against the measures around it."""
        gains = {}
        for i in range(1, len(self.results) - 1, 2):
            off, fps, p97 = self.results[i]
            around = (self.results[i - 1][1] + self.results[i + 1][1]) / 2
            pace = max(self.results[i - 1][2], self.results[i + 1][2])
            key = tuple(sorted(off))
            gain = fps / around if p97 <= pace * 1.05 + 1 else 0.0
            gains[key] = min(gains.get(key, 99.0), gain)
        key = max(gains, key=gains.get)
        return (set(key), gains[key]) if gains[key] >= self.SPEED_MIN else (set(), gains[key])

    def speed_verdict(self):
        best, gain = self.best()
        text = ", ".join(f"{sorted(o) or 'all on'}: {f:.1f}" for o, f, _ in self.results)
        if best:
            before = statistics.fmean(r[1] for r in self.results if not r[0])
            after = statistics.fmean(r[1] for r in self.results if r[0] == best)
            self.speed, self.off, self.saved = [round(before, 1), round(after, 1)], set(best), None
            self.done(f"faster without {sorted(best)} (FPS {text})")
        else:
            # this may have been a menu, a film or a loading screen: a second time in this start, and then in another
            # start of the game, before it is settled
            self.speed_tries += 1
            self.speed_at = time.monotonic() + self.SPEED_AGAIN_S
            self.speed = None
            if self.speed_tries >= 2 or self.rechecked:
                self.slow_no.append(self.run)
                self.speed = False if len(set(self.slow_no)) >= 2 else None
            self.done(f"no core set is faster (FPS {text})")
        return self.off

    def test(self, now, steady, gpu_auto):
        el = now - self.t0
        down = self.phase % 2 == 1
        if not steady:
            self.abort("scene changed during the test")
            return self.off
        if el >= self.SETTLE_S:
            w = power_w()
            if w is not None:
                self.samples.append(w)
        if el >= 1.5:
            stats = self.fps.ref.stats(min(el - 1.0, 3.0))
            if down and stats is not None and stats[0] < self.fps.ref.goal() * 0.95:
                self.vote((), f"{stats[0]:.1f} FPS without cores {self.cand}: they are needed")
                return self.off
        if el >= self.SETTLE_S + self.MEASURE_S:
            stats = self.fps.ref.stats(self.MEASURE_S)
            if stats is None or not self.samples:
                self.abort("no frames during the test")
                return self.off
            work = gpu_auto.work(self.MEASURE_S) if gpu_auto is not None else None
            self.rounds.append((statistics.fmean(self.samples), stats[0], stats[1], work))
            self.samples, self.t0 = [], now
            self.phase += 1
            down = self.phase % 2 == 1
            diffs = [a[0] - b[0] for a, b in zip(self.rounds[0::2], self.rounds[1::2])]
            if self.phase >= self.PAIRS * 2 or not down and self.phase >= 4 and max(diffs) <= 0:
                self.verdict()  # it took more power every time so far: no need for the rest
                return self.off
        return set(self.cand) if down else set()

    def verdict(self):
        on, off = self.rounds[0::2], self.rounds[1::2]
        works = [r[3] for r in self.rounds if r[3]]
        if works and max(works) > min(works) * 1.25 + 10:
            self.abort(f"GPU work moved {min(works):.0f}-{max(works):.0f} MHz during the test")
            return
        diffs = [a[0] - b[0] for a, b in zip(on, off)]
        gain = statistics.fmean(diffs)
        noise = statistics.stdev(diffs) / len(diffs) ** 0.5
        watts = statistics.fmean(r[0] for r in on)
        pace_on, pace_off = statistics.median(r[2] for r in on), statistics.median(r[2] for r in off)
        text = f"cores {self.cand} off: {gain:+.2f} W saved of {watts:.2f} (noise {noise:.2f}), p97 {pace_on:.1f} -> {pace_off:.1f} ms"
        if gain > max(watts * self.MIN_SAVE, 2 * noise) and pace_off <= pace_on * 1.08 + 1:
            self.vote(self.cand, text + ", kept", round(gain, 2))
        else:
            self.vote((), text + ", not worth it")


def clean_env():
    env = dict(os.environ)
    for key in ("LD_LIBRARY_PATH", "LD_PRELOAD", "PYTHONHOME", "PYTHONPATH"):
        env.pop(key, None)
    return env


# Armada's power daemon puts its profile back. Its own tool can't start in an x86 Decky (installed before November 2026 and run through
# FEX, whose Python has no gi): there busctl asks the daemon for the same thing, or the clocks would stay at the closed game's limits.
RELOAD = ["/bin/sh", "-c", "/usr/bin/armada-power reload 2>/dev/null || exec /usr/bin/busctl --system call "
                           "org.armada.Power /org/armada/Power org.armada.Power1 Reload"]


def powerd_reload():
    try:
        subprocess.run(RELOAD, timeout=15, env=clean_env(), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        decky.logger.warning(f"armada-power reload failed: {exc}")
        return False


DEVICE_ENV = "/usr/libexec/armada/device-env"
_RX_KIND = re.compile(r"(?m)^ARMADA_(LITTLE|BIG|PRIME)_CORES=(.*)$")


def core_kinds(text, present, policies, power):
    """The chip's small, big and prime cores. `text` is what Armada says about this device: it knows every chip it runs on (its big cores
    include the prime ones), so one it learns later needs nothing here. Where it does not say, the small cores have less than half the
    `power` (cpu_capacity) of the strongest one, and the prime ones are the last clock group."""
    kinds = {}
    for kind, cpus in _RX_KIND.findall(text):
        kinds[kind] = [c for c in parse_cpus(cpus.replace("\\", "").strip(" '\"")) if c in present]
    if not kinds.get("BIG"):
        top = max(power.values(), default=0)
        kinds["LITTLE"] = [c for c in present if power.get(c, 0) * 2 < top]
        kinds["BIG"] = [c for c in present if c not in kinds["LITTLE"]]
        kinds["PRIME"] = [c for c in ints(policies[-1]["cpus"]) if c in present] if len(policies) > 1 else []
    return kinds.get("LITTLE", []), kinds["BIG"], kinds.get("PRIME", [])


def core_sets(present, little, big, prime):
    """The shortcuts over the core map: [name, the cores it turns off]. All, only the big and only the small ones, as Armada Control has
    them; a chip without small cores (8 Elite) has its prime ones instead, alone or with two more. Two cores are always left."""
    def only(kind):
        return [c for c in present if c not in kind]
    sets = [["only_big", only(big)], ["only_small", only(little)]] if little else [["few", only(prime)[2:]], ["only_big", only(prime)]]
    sets = [s for s in sets if s[1] and len(present) - len(s[1]) >= Cores.MIN_ON]
    return [["all", []]] + sets if sets else []


def core_shortcuts():
    try:
        text = subprocess.run([DEVICE_ENV], timeout=5, env=clean_env(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              check=True).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError) as exc:
        decky.logger.warning(f"device-env: {exc}")
        text = ""
    present = Cores.present()
    power = {c: int(read(os.path.join(CPU_SYS, f"cpu{c}", "cpu_capacity"), "0") or 0) for c in present}
    return core_sets(present, *core_kinds(text, present, cpu_policies(), power))


LIMITERS = ("gamescope", "mangohud", "off")
MANGOHUD_DIR = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "mangohud")
MANGOHUD_ENV = "MANGOHUD=1 MANGOHUD_CONFIGFILE="
FEATURES = "/usr/share/armada/plugin-features"
WRAPPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "launch.sh")


def runs_wrapper():
    """Whether the system runs the wrapper in plugin.json for every game: launch options are then left alone."""
    return "launch.wrapper" in read(FEATURES).split()


def limiter_of(cfg):
    value = cfg.get("limiter") if isinstance(cfg, dict) else None
    return value if value in LIMITERS else "gamescope"


def mangohud_conf(appid):
    return os.path.join(MANGOHUD_DIR, f"{appid}.conf")


def mangohud_fps(cfg):
    """The MangoHud limit for a game: its target when MangoHud is the chosen lock, else 0 (no limit)."""
    if not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return 0
    return (fps_target(cfg) or 0) if limiter_of(cfg) == "mangohud" else 0


MANGOHUD_METHODS = ("early", "late")


def mangohud_method(cfg):
    """fps_limit_method: early (sleeps before present, evenest frame times) or late (after present, least latency)."""
    value = cfg.get("mh_method") if isinstance(cfg, dict) else None
    return value if value in MANGOHUD_METHODS else "early"


def write_mangohud_conf(appid, fps, method="early"):
    """The MangoHud layer is loaded in every game that has a profile (by launch.sh, or by MANGOHUD=1 in its launch
    options where the system does not run launch.sh), draws nothing (Steam's overlay is mangoapp) and only limits
    the FPS. It re-reads this file when it changes, so the lock goes on, off or to a new value with the game
    running; 0 = no limit."""
    text = f"no_display\nfps_limit={int(fps)}\nfps_limit_method={method}\n"
    path = mangohud_conf(appid)
    if read(path) == text.strip():
        return
    os.makedirs(MANGOHUD_DIR, exist_ok=True)
    os.chmod(MANGOHUD_DIR, 0o755)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, 0o644)


class FpsLimiter:
    """Which FPS lock the running game has, for the panel and the MangoHud config file.

    gamescope: Steam's frame limit as the QAM Performance tab sets it on Armada (client settings
    gamescope_disable_framelimit off + gamescope_app_target_framerate), by the frontend because only Steam's JS
    reaches them. Writing the GAMESCOPE_FPS_LIMIT X property or the perf store's SetFPSLimit did nothing. mangohud: the MangoHud layer inside the game (the launch options get MANGOHUD=1 and
    this game's config file; the panel writes them), from the next launch; it re-reads its file live (TLOU
    2026-11-18: 29.9 and 39.8 FPS). Until the layer is seen in the game's memory, Steam's limit is used."""
    CHECK_LAYER_S = 10.0

    def __init__(self):
        self.kind = "off"
        self.layer = {}  # appid -> True once libMangoHud is in one of its processes
        self.layer_t = 0.0
        self.key = None
        self.since = 0.0
        self.fps = None
        self.last_appid = None

    def layer_loaded(self, appid, reapers):
        if self.layer.get(appid):
            return True
        now = time.monotonic()
        if now - self.layer_t < self.CHECK_LAYER_S:
            return False
        self.layer_t = now
        for reaper in reapers:
            for pid in descendants(reaper):
                try:
                    with open(f"/proc/{pid}/maps", "rb") as f:
                        if b"libMangoHud" in f.read():
                            self.layer[appid] = True
                            return True
                except OSError:
                    continue
        return False

    def update(self, appid, cfg, reapers):
        fps = fps_target(cfg)
        kind = limiter_of(cfg) if appid and fps else "off"
        try:
            if appid:
                write_mangohud_conf(appid, mangohud_fps(cfg), mangohud_method(cfg))
            if self.last_appid and self.last_appid != appid:
                write_mangohud_conf(self.last_appid, 0)  # profile turned off with the game running: lock off
        except OSError as exc:
            decky.logger.warning(f"mangohud config: {exc}")
        self.last_appid = appid
        if kind == "mangohud" and not self.layer_loaded(appid, reapers):
            kind = "mangohud-pending"
        if (appid, kind, fps) != self.key:
            self.key, self.since = (appid, kind, fps), time.monotonic()
        self.kind, self.fps = kind, fps
        if not appid:
            self.layer.clear()

    def holds(self, probe):
        """False when the game still runs over the limit 10 s after it was set (a native port under Steam's limit,
        a value Steam does not offer), None when that can't be told."""
        # not for gamescope: under its limiter the app frame times gamescope reports did not match (Yakuza at a 30
        # limit read 60-83 FPS while drawing 3 W less, 2026-11-18), so this check would cry wolf
        if self.kind != "mangohud" or probe is None or not self.fps:
            return None
        if time.monotonic() - self.since < 10:
            return None
        frames = probe.window(5.0)
        if len(frames) < self.fps * 2:
            return None
        return frame_stats(frames)[0] <= self.fps * 1.08


OLD_DIR = "energia-por-jogo"  # the plugin's folder before it was called Aparejo; Decky names the settings after it


def adopt_old_settings():
    """Installed by hand as energia-por-jogo, then updated from a release zip (folder Aparejo): Decky gives the plugin a
    new, empty settings folder. Bring the profiles along, and point the old MangoHud folder (its path is in the games'
    launch options) at the new one."""
    here = os.path.normpath(decky.DECKY_PLUGIN_SETTINGS_DIR)
    old = os.path.join(os.path.dirname(here), OLD_DIR)
    if old == here or os.path.exists(SETTINGS) or not os.path.isfile(os.path.join(old, "games.json")):
        return False
    os.makedirs(here, exist_ok=True)
    with open(os.path.join(old, "games.json"), encoding="utf-8") as f:
        text = f.read()
    json.loads(text)  # a broken file is not worth copying
    tmp = SETTINGS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, SETTINGS)
    old_mh = os.path.join(old, "mangohud")
    os.makedirs(MANGOHUD_DIR, exist_ok=True)
    os.chmod(MANGOHUD_DIR, 0o755)
    if os.path.isdir(old_mh) and not os.path.islink(old_mh):
        os.rename(old_mh, old_mh + ".old")
        os.symlink(MANGOHUD_DIR, old_mh)
    decky.logger.info(f"profiles brought over from {old}")
    return True


class UpdateError(Exception):
    """Its text is a key the panel translates: network, github, no_zip, checksum, bad_zip, not_newer."""


class Updater:
    """New versions from the project's GitHub releases (Decky only updates plugins of its own store).

    One GET to GitHub's public API, at most once a day by itself and never when turned off; nothing about the player is
    sent. Installing goes through Decky's own install-from-URL, which asks the player and checks the sha256. Decky
    removes the old plugin before it checks, so the zip is downloaded and verified here first."""
    REPO = "HugareBR/aparejo"
    EVERY_S = 24 * 3600
    AGAIN_S = 3600
    MAX_ZIP = 16 << 20
    FILE = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "update.json")
    CA_FILES = ("/etc/pki/tls/certs/ca-bundle.crt", "/etc/ssl/certs/ca-certificates.crt", "/etc/ssl/cert.pem")
    RX = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")

    def __init__(self):
        self.lock = threading.Lock()
        try:
            with open(self.FILE, encoding="utf-8") as f:
                data = json.load(f)
            self.data = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            self.data = {}

    @classmethod
    def version(cls, text):
        m = cls.RX.match(str(text or "").strip())
        return tuple(int(x) for x in m.groups()) if m else None

    @staticmethod
    def installed():
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "package.json"), encoding="utf-8") as f:
                return str(json.load(f).get("version") or "")
        except (OSError, ValueError):
            return ""

    def newer(self):
        latest = self.version(self.data.get("latest"))
        return bool(latest and self.data.get("url") and latest > (self.version(self.installed().split("-")[0]) or (0,)))

    def state(self):
        return {"installed": self.installed(), "latest": self.data.get("latest"), "available": self.newer(),
                "auto": self.data.get("auto") is not False, "checked": self.data.get("checked"),
                "error": self.data.get("error")}

    def save(self):
        os.makedirs(os.path.dirname(self.FILE), exist_ok=True)
        with open(self.FILE + ".tmp", "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=1)
        os.replace(self.FILE + ".tmp", self.FILE)

    def get(self, url, limit, accept="*/*"):
        import ssl
        ca = next((c for c in self.CA_FILES if os.path.exists(c)), None)
        req = urllib.request.Request(url, headers={"User-Agent": "Aparejo", "Accept": accept})
        try:
            with urllib.request.urlopen(req, timeout=20, context=ssl.create_default_context(cafile=ca)) as r:
                data = r.read(limit + 1)
        except urllib.error.HTTPError as exc:
            raise UpdateError("github") from exc
        except (OSError, ValueError) as exc:
            raise UpdateError("network") from exc
        if len(data) > limit:
            raise UpdateError("bad_zip")
        return data

    def due(self):
        if self.data.get("auto") is False:
            return False
        age = time.time() - (self.data.get("checked") or 0)
        return not 0 <= age < (self.AGAIN_S if self.data.get("error") else self.EVERY_S)

    def check(self, force=False):
        with self.lock:
            if not force and not self.due():
                return self.state()
            self.data["checked"] = time.time()
            try:
                raw = self.get(f"https://api.github.com/repos/{self.REPO}/releases/latest", 1 << 20,
                               "application/vnd.github+json")
                try:
                    rel = json.loads(raw)
                    ver = ".".join(str(x) for x in self.version(rel["tag_name"]))
                    assets = {a["name"]: a for a in rel["assets"]}
                except (ValueError, KeyError, TypeError) as exc:
                    raise UpdateError("github") from exc
                asset = assets.get(f"Aparejo-v{ver}.zip") or {}
                url, digest = str(asset.get("browser_download_url") or ""), str(asset.get("digest") or "")
                ok = url.startswith(f"https://github.com/{self.REPO}/releases/download/")
                self.data.update(latest=ver, url=url if ok else None, error=None,
                                 sha256=digest[7:].lower() if re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest) else None)
                decky.logger.info(f"update check: latest {ver}, installed {self.installed()}")
            except UpdateError as exc:
                self.data["error"] = str(exc)
                decky.logger.warning(f"update check: {exc} ({exc.__cause__})")
            self.save()
            return self.state()

    def set_auto(self, on):
        self.data["auto"] = bool(on)
        self.save()
        return self.state()

    def prepare(self):
        """The arguments for Decky's utilities/install_plugin, after downloading and checking the zip."""
        with self.lock:
            if not self.newer():
                raise UpdateError("not_newer")
            ver, sha = self.data["latest"], self.data.get("sha256")
            if not sha:
                raise UpdateError("checksum")
            blob = self.get(self.data["url"], self.MAX_ZIP)
            if hashlib.sha256(blob).hexdigest() != sha:
                raise UpdateError("checksum")
            try:
                z = zipfile.ZipFile(io.BytesIO(blob))
                roots = {n.split("/")[0] for n in z.namelist()}
                root = roots.pop() if len(roots) == 1 else ""
                good = json.loads(z.read(f"{root}/plugin.json"))["name"] == "Aparejo" and \
                    json.loads(z.read(f"{root}/package.json"))["version"] == ver and \
                    z.read(f"{root}/main.py") and z.read(f"{root}/dist/index.js")
            except (zipfile.BadZipFile, KeyError, ValueError) as exc:
                raise UpdateError("bad_zip") from exc
            if not good:
                raise UpdateError("bad_zip")
            decky.logger.info(f"update {ver}: zip checked, handing it to Decky")
            return {"url": self.data["url"], "name": "Aparejo", "version": ver, "hash": sha}


def migrate(games):
    """Before 0.3.0 an FPS target did nothing with fixed clocks. Now the lock holds in every mode, so for those games
    it starts turned off: updating changes nothing until the player asks for it."""
    changed = False
    for cfg in games.values():
        if isinstance(cfg, dict) and not cfg.get("v"):
            if game_mode(cfg) == "off" and fps_target(cfg):
                cfg["limiter"] = "off"
            cfg["v"] = 3
            changed = True
    return changed


class Plugin:
    games = {}
    store_lock = threading.Lock()
    CORES_LIVE = False  # until the core tests have been tried next to CpuAuto in real games
    fps_next = cores_next = 0.0
    errors = passes = 0
    tracing = False  # only a development build ("-" in its version) writes its sessions down
    trace_of = trace_to = None
    TRACES = 40  # files kept
    trace_next = 0.0
    zones = ()
    limiter = None
    active = None
    restore_at = None
    fresh = False
    missing = 0
    SOON_S = 0.04  # between two passes at least
    stopped = None
    shutting = False
    auto_thread = None
    task = None
    auto = None
    auto_appid = None
    auto_key = None
    auto_ceiling = 0
    auto_floor = 0
    scan = None
    running = ()
    fps = None
    fps_appid = None
    fps_key = None
    fps_error = ""
    probe = None
    ref = None
    cores = None
    meter = None
    core_auto = None
    core_sets = None
    floors = collections.deque(maxlen=40)  # the GPU's minimum clock, the last times the panel asked (every 3 s, open or not)
    floors_of = None
    policies = ()
    soft_key = None
    updater = None
    update_task = None

    # ---- settings -------------------------------------------------------------------------------------------
    def load(self):
        try:
            with open(SETTINGS, encoding="utf-8") as f:
                data = json.load(f)
            self.games = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            self.games = {}

    def store(self):
        with self.store_lock:  # the panel, the controllers and a new game may all want to write
            os.makedirs(os.path.dirname(SETTINGS), exist_ok=True)
            tmp = SETTINGS + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(dict(self.games), f, indent=2, sort_keys=True)
                f.write("\n")
            os.replace(tmp, SETTINGS)

    async def new_games(self):
        """Settings for the games opened for the first time (see untouched): the panel is ready for the player to start from there."""
        new = sorted(appid for appid in self.scan.launched if appid not in self.games)
        if not new or self.shutting:
            return
        for appid in new:
            self.games[appid] = {"enabled": True, "untouched": True, "mode": "off", "cpu": {}, "v": 3}
        decky.logger.info(f"first time for {', '.join(new)}: settings made, nothing applied until one is chosen")
        await asyncio.to_thread(self.store)

    # ---- applying -------------------------------------------------------------------------------------------
    def apply(self, cfg, first):
        mode = game_mode(cfg)
        # With the CPU automatic, CpuAuto owns the CPU caps (the saved ones are its ceilings).
        for policy in (cpu_policies() if self.fps is None else []):
            khz = (cfg.get("cpu") or {}).get(str(policy["id"]))
            if not isinstance(khz, int):
                continue
            want = at_most(policy["freqs"], khz)
            if policy["max"] != want:
                write(os.path.join(policy["path"], "scaling_max_freq"), want)
        gpu = gpu_device()
        # "userspace" = Steam's manual GPU clock; leave that alone.
        # With the GPU automatic, GpuAuto owns min and max (gpu_max/gpu_min are its ceiling and floor).
        if not gpu or gpu["governor"] == "userspace" or mode in ("gpu", "both"):
            return
        want_max = cfg.get("gpu_max")
        want_min = cfg.get("gpu_min")
        new_max = at_most(gpu["freqs"], want_max) if isinstance(want_max, int) else gpu["max"]
        if isinstance(want_min, int):
            new_min = at_most(gpu["freqs"], want_min)
            # After the first pass the min is only raised: another plugin (Vela's GPU floor) may lift it during
            # the game and must not be fought.
            if not first:
                new_min = max(new_min, gpu["min"])
        else:
            new_min = gpu["min"]
        new_min = min(new_min, new_max)
        if new_max == gpu["max"] and new_min == gpu["min"]:
            return
        if new_max < gpu["min"]:
            write(os.path.join(gpu["path"], "min_freq"), new_min)
            write(os.path.join(gpu["path"], "max_freq"), new_max)
        else:
            write(os.path.join(gpu["path"], "max_freq"), new_max)
            write(os.path.join(gpu["path"], "min_freq"), new_min)

    def known_policies(self):
        """The CPU policies, with the ones that vanished because all their cores are off kept from before."""
        now = cpu_policies()
        ids = {p["id"] for p in now}
        out = sorted(now + [p for p in self.policies if p["id"] not in ids], key=lambda p: p["id"])
        self.policies = out
        return out

    def game_pids(self):
        return list(self.auto.pids_all) if self.auto is not None else []

    @staticmethod
    def game_procs(reapers):
        """Every process of the game (not just the ones on the GPU)."""
        out = set()
        for pid in reapers:
            out |= set(descendants(pid)) | {pid}
        return out

    def soft_update(self, cfg):
        """Ceilings and floor moved in the panel: the running search goes on within them."""
        gpu = gpu_device()
        if gpu:
            self.auto_ceiling = cfg.get("gpu_max") if isinstance(cfg.get("gpu_max"), int) else gpu["freqs"][-1]
            self.auto_floor = cfg.get("gpu_min") if isinstance(cfg.get("gpu_min"), int) else 0
        if self.fps is not None:
            self.fps.set_ceilings({int(k): v for k, v in (cfg.get("cpu") or {}).items() if isinstance(v, int)})

    def update_cores(self, cfg):
        """Turns off what this game's profile asks for (nothing without a game)."""
        if self.shutting:
            return  # they are all on again, and stay so
        off = set(manual_off(cfg))
        if self.core_auto is not None and cfg:
            off |= self.core_auto.off if self.core_auto.state == "on" else set()
            if self.core_auto.state in ("test", "speed"):
                return  # auto_loop is switching them
        if self.cores.apply(off) and self.fps is not None:
            self.fps.write_all()  # a policy that comes back has its own cap again

    def update_controllers(self, target, reapers):
        """Starts/stops, for the running game, the frame probe, GpuAuto and CpuAuto as its mode asks."""
        cfg = self.games.get(target) if target else None
        mode = game_mode(cfg)
        fps = fps_target(cfg)
        want_cpu = mode in ("cpu", "both") and fps is not None
        want_gpu = mode in ("gpu", "both")
        gpu = gpu_device()
        gpu_ok = bool(gpu) and gpu["governor"] != "userspace"
        # GpuAuto also runs (only measuring) for the CPU alone: the CPU search reads the GPU's busy and work
        want_gpu_obj = gpu_ok and (want_gpu or want_cpu)
        # restart everything when the game or what was saved for it changes (an edit in the panel)
        key = None
        if target and (want_gpu_obj or want_cpu or fps):
            key = (target, mode, fps, want_cpu and cfg.get("cores_auto") is not False, tuple(manual_off(cfg)))
        soft = json.dumps([cfg.get("cpu"), cfg.get("gpu_max"), cfg.get("gpu_min")], sort_keys=True) if cfg else None
        if key is not None and key == self.auto_key and soft != self.soft_key:
            self.soft_update(cfg)
        self.soft_key = soft
        if key == self.auto_key and not (key and want_gpu_obj and self.auto is None):
            if self.auto is not None:
                force = reapers != self.auto.reapers
                self.auto.reapers = reapers
                self.auto.refresh_pids(force)
            return
        had = self.auto is not None and self.auto.control or self.fps is not None
        if self.fps is not None:
            self.fps.close()
        self.auto_key = key
        self.auto = None
        self.fps = None
        self.ref = None
        self.core_auto = None
        self.meter.reset()
        if not fps and self.probe is not None:
            self.probe.close()
            self.probe = None
        if had and target:
            # back to fixed limits, or new limits: start from the profile again, then apply this game's limits
            powerd_reload()
            self.fresh = True
        if key is None:
            return
        if fps and self.probe is None:
            try:
                self.probe = FrameProbe()
                self.fps_error = ""
            except OSError as exc:
                self.fps_error = f"sem leitura de FPS ({exc})"
                decky.logger.error(f"frame probe: {exc!r}")
        learned = cfg.get("fps_learned") if (cfg.get("fps_learned") or {}).get("target") == fps else None
        if learned and (learned.get("v") != 3 or not isinstance(learned.get("fps"), (int, float))):
            learned = None  # from before 0.3.0: nearly always just the ceilings
        if fps and self.probe is not None:
            base = float(learned["p97"]) if want_cpu and learned and learned.get("p97") else None
            base_fps = learned.get("fps") if base and isinstance(learned.get("fps"), (int, float)) else None
            self.ref = FrameRef(self.probe, fps, base, base_fps)
        if want_gpu_obj:
            self.auto = GpuAuto(gpu["path"], gpu["freqs"], reapers, control=want_gpu)
            self.auto.ref = self.ref
            self.auto_appid = target
            self.auto_ceiling = cfg.get("gpu_max") if isinstance(cfg.get("gpu_max"), int) else gpu["freqs"][-1]
            self.auto_floor = cfg.get("gpu_min") if isinstance(cfg.get("gpu_min"), int) else 0
            decky.logger.info(f"GPU auto ({'control' if want_gpu else 'measure'}) on for {target}, "
                              f"{len(self.auto.pids)} GPU process(es)")
        if want_cpu and self.ref is not None:
            policies = self.known_policies()
            ceilings = {}
            for p in policies:
                khz = (cfg.get("cpu") or {}).get(str(p["id"]))
                ceilings[p["id"]] = khz if isinstance(khz, int) else p["freqs"][-1]

            def save_learned(found, appid=target, value=fps):
                game = self.games.get(appid)
                if isinstance(game, dict) and game.get("fps_target") == value:
                    cores = (game.get("fps_learned") or {}).get("cores")
                    game["fps_learned"] = {**found, "target": value}
                    if cores is not None and "cores" not in found:
                        game["fps_learned"]["cores"] = cores
                    try:
                        self.store()
                    except OSError as exc:
                        decky.logger.warning(f"save learned floors: {exc}")

            live = self.auto is not None and WorkMeter.works()
            self.fps = (CpuAuto if live else CpuSteps)(fps, policies, ceilings, learned, save_learned, self.ref, self.meter)
            if live:
                self.auto.by_cause = True
                if isinstance((learned or {}).get("room"), (int, float)):
                    self.auto.room = min(max(learned["room"], GpuAuto.ROOM_MIN), GpuAuto.FULL)
            if key[3] and (not live or self.CORES_LIVE):
                def save_cores(result):
                    game = self.games.get(target)
                    entry = game.get("fps_learned") if isinstance(game, dict) else None
                    save_learned({**(entry or self.fps.learned_entry(self.fps.caps())), "cores": result})

                chosen = [] if self.cores.noted else narrowed(reapers)
                if chosen:
                    decky.logger.info(f"core auto: off, the game was started on cores {chosen} only")
                self.core_auto = None if chosen else CoreAuto(self.cores, self.meter, self.fps, manual_off(cfg), policies,
                                          (learned or {}).get("cores"), save_cores, min(reapers, default=0))
            self.fps_appid = target
            decky.logger.info(f"FPS target {fps} ({mode}) on for {target}, ceilings {ceilings}, learned {learned}")

    def auto_run(self):
        """The controllers' own thread (a hop from asyncio for every pass costs as much as its work): every PERIOD_S, and
        when a frame is late at once and again right after."""
        try:
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), -10)  # a game that takes every core must not starve it
        except OSError:
            pass
        self.zones = glob.glob("/sys/class/thermal/thermal_zone[0-9]*/temp")
        late = False
        while not self.stopped.is_set():
            if self.auto is None and self.fps is None and self.ref is None or not self.active:
                self.stopped.wait(0.5)
                continue
            began, probe = time.monotonic(), self.probe
            self.auto_pass()
            self.passes += 1
            if self.tracing and began >= self.trace_next:
                self.trace_next = began + 1.0
                self.trace(began)
            if probe is None:
                self.stopped.wait(GpuAuto.PERIOD_S)
                continue
            late = probe.late.wait(self.SOON_S if late else GpuAuto.PERIOD_S)
            if late:
                probe.late.clear()
                time.sleep(max(began + self.SOON_S - time.monotonic(), 0))

    def auto_pass(self):
        auto, fps, ref, probe = self.auto, self.fps, self.ref, self.probe
        now = time.monotonic()
        if auto is not None:
            try:
                auto.step(self.auto_ceiling, self.auto_floor)
            except Exception as exc:
                decky.logger.error(f"gpu auto: {exc!r}")
        if probe is None or now < self.fps_next:
            return
        self.fps_next = now if fps is not None and fps.LIVE else now + CpuSteps.CHECK_S
        try:
            if ref is not None:
                ref.update()
            if fps is None:
                return
            if auto is not None:
                self.meter.update(auto.pids_all)
            fps.step(probe, auto)
            if fps.broken:
                decky.logger.error("thread work: it misses most of what the threads do here, back to going by the frames")
                WorkMeter.checked, self.auto_key = False, None  # the next tick starts over with CpuSteps
                return
            if self.core_auto is not None and ref is not None and ref.base is not None and now >= self.cores_next:
                self.cores_next = now + 1.0
                self.step_cores(auto)
            self.errors = 0
        except Exception as exc:
            self.errors += 1
            if self.errors <= 5:
                decky.logger.error(f"fps auto: {exc!r}", exc_info=True)
            if self.errors == 5 and self.fps is not None and self.fps.LIVE:
                decky.logger.error("fps auto: it keeps failing, back to going by the frames")
                WorkMeter.checked, self.auto_key = False, None  # the next tick starts over with CpuSteps

    def trace(self, now):
        """One line a second of what the controllers see and do, to judge a session by."""
        auto, fps, probe = self.auto, self.fps, self.probe
        if fps is None or probe is None or not fps.LIVE:
            return
        try:
            if self.trace_of is not fps:
                self.trace_of = fps
                folder = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "trace")
                os.makedirs(folder, exist_ok=True)
                old = [f for f in glob.glob(os.path.join(folder, "*.csv")) if re.fullmatch(r"\d+-\d+\.csv", os.path.basename(f))]
                for path in sorted(old, key=lambda f: int(f[:-4].rsplit("-", 1)[1]))[:1 - self.TRACES]:
                    os.unlink(path)
                self.trace_to = os.path.join(folder, f"{self.active}-{int(time.time())}.csv")
                with open(self.trace_to, "w", encoding="utf-8") as f:
                    f.write("time,W,fps,worst,over12,over15,small,big,gpu,busy,gwork,lead,home,load,need,usual,heavy,margin,room,"
                            "threads,hogs,state,temp,passes,cpu_ms\n")
            goal, frames = 1000 / fps.target, probe.window(1.0)
            lead, per = fps.lead, fps.work.per[fps.order[0]] * 1000  # speeds as MHz of a small core
            heavy, times = fps.heavy(now)
            row = [f"{time.time():.1f}", f"{power_w() or 0:.2f}", f"{frame_stats(frames)[0]:.1f}", f"{max(frames, default=0):.0f}",
                   sum(ms > goal * 1.2 for ms in frames), sum(ms > goal * 1.5 for ms in frames)]
            row += [fps.khz(q) // 1000 for q in fps.order[:2]]
            row += [(auto.written or 0) // 1000000, f"{auto.load(1.0):.2f}", f"{auto.work(1.0) or 0:.0f}"] if auto is not None else [0, 0, 0]
            row += [lead.tid, lead.home, f"{lead.load:.2f}", f"{lead.need / per:.0f}", f"{lead.usual / per:.0f}"] if lead is not None else [0, 0, 0, 0, 0]
            row += [f"{min(heavy, lead.usual * times) / per if lead is not None else 0:.0f}", f"{fps.margin:.2f}",
                    f"{auto.room if auto is not None else 0:.2f}", len(fps.work.threads), sum(t.hog for t in fps.work.threads.values()),
                    "idle" if fps.idle_fault else "test" if fps.test is not None else "push" if fps.t < fps.push[0] else fps.state,
                    max((int(read(z, "0") or 0) for z in self.zones), default=0) // 1000, self.passes, f"{time.thread_time() * 1000:.0f}"]
            with open(self.trace_to, "a", encoding="utf-8") as f:
                f.write(",".join(map(str, row)) + "\n")
        except Exception as exc:
            decky.logger.error(f"trace: {exc!r}", exc_info=True)
            self.trace_of = fps
            self.trace_next = now + 30

    def step_cores(self, auto):
        with self.core_lock:
            ca = self.core_auto
            if ca is None or not self.active:
                return
            off = ca.step(auto)
            if self.cores.apply(off | ca.base) and self.fps is not None:
                self.fps.write_all()

    def tick(self):
        if self.shutting:
            return
        games = self.scan.games()
        running = set(games)
        self.running = sorted(running)
        target = None
        for appid in sorted(running):
            if applies(self.games.get(appid)):
                target = appid
                break
        self.update_controllers(target, games.get(target, []))
        self.limiter.update(target, self.games.get(target) if target else None, games.get(target, []))
        if games.get(target):
            self.cores.procs = lambda reapers=tuple(games[target]): self.game_procs(reapers)
        if self.ref is not None:
            self.ref.hitches = self.limiter.kind != "gamescope"
        if target:
            first = self.active != target or self.fresh
            self.fresh = False
            if self.active != target:
                decky.logger.info(f"game {target} running: applying {self.games[target]}")
            self.active = target
            self.missing = 0
            self.restore_at = None
            with self.core_lock:
                self.update_cores(self.games[target])
            self.apply(self.games[target], first)
            return
        if self.active and self.active in running and not applies(self.games.get(self.active)):
            self.missing = MISSING_TICKS  # turned off or removed while running: restore now
        if self.active:
            # Steam relaunches some games right after start (Sifu: a ~2 s gap); wait before restoring.
            self.missing += 1
            if self.missing < MISSING_TICKS:
                return
            self.missing = 0
            decky.logger.info(f"game {self.active} gone: restoring the Armada profile")
            self.active = None
            with self.core_lock:
                self.update_cores(None)  # before the reload: it writes the caps of every policy
            powerd_reload()
            self.floors.clear()
            # Again a little later: Vela's GPU floor restores its own saved min on its 10 s pass.
            self.restore_at = time.monotonic() + 12
        elif self.restore_at and time.monotonic() >= self.restore_at:
            self.restore_at = None
            powerd_reload()
            self.floors.clear()

    async def loop(self):
        while True:
            try:
                await asyncio.to_thread(self.tick)
                await self.new_games()
            except Exception as exc:
                decky.logger.error(f"tick: {exc!r}")
            await asyncio.sleep(TICK_S)

    # ---- frontend calls -------------------------------------------------------------------------------------
    async def get_state(self):
        policies = await asyncio.to_thread(self.known_policies)
        await asyncio.to_thread(self.meter.update, self.game_pids())
        gpu = await asyncio.to_thread(gpu_device)
        if gpu:  # the driver raises it for 50 ms when a frame is late, and the settings of a game start from what the panel shows
            limits = (self.active, gpu["max"], tuple(p["max"] for p in policies))
            if limits != self.floors_of:  # another profile of Armada, or the end of a game with settings: start over
                self.floors_of = limits
                self.floors.clear()
            self.floors.append(gpu["min"])
            gpu["min"] = min(self.floors, default=gpu["min"])
        running = list(self.running)  # from the last tick (every 2 s)
        auto, fps, ref = self.auto, self.fps, self.ref
        core_auto = self.core_auto
        if self.core_sets is None:
            self.core_sets = await asyncio.to_thread(core_shortcuts)
        online = Cores.online()
        busy = dict(self.meter.busy)
        used, crit = self.meter.used(), self.meter.crit()
        return {
            "cores": [{"id": c, "on": c in online and c not in self.cores.ban, "busy": round(busy.get(c, 0.0), 2)} for c in Cores.present()],
            "core_sets": self.core_sets,
            "core_tests": fps is None or not fps.LIVE or self.CORES_LIVE,
            "core_auto": None if core_auto is None else {
                "appid": self.fps_appid, "state": core_auto.state, "off": sorted(core_auto.off or core_auto.cand
                                                                                 if core_auto.state in ("test", "speed")
                                                                                 else core_auto.off),
                "saves": core_auto.saved, "speed": core_auto.speed or None,
                "done": core_auto.state not in ("test", "speed") and not core_auto.more()},
            "usage": None if used is None else {"cores": round(used, 1), "crit": round(crit or 0.0, 2)},
            "policies": [{k: p[k] for k in ("id", "cpus", "freqs", "max")} for p in policies],
            "gpu": None if not gpu else {k: gpu[k] for k in ("freqs", "max", "min", "governor")},
            "games": self.games,
            "running": running,
            "active": self.active,
            # Vela (upscale plugin) keeps a live file per game it is set up for
            "vela": [a for a in running if os.path.exists(f"/tmp/vela-live/{a}.ini")],
            "auto": None if auto is None or not auto.control else {
                "appid": self.auto_appid, "busy": round(auto.busy, 2),
                "mhz": (gpu["max"] // 1000000) if gpu else 0, "processes": len(auto.pids)},
            "fps": None if fps is None else {
                "appid": self.fps_appid, "target": fps.target, "fps": round(fps.fps, 1),
                "state": "idle" if fps.idle_fault else fps.state, "cpu": {k: v // 1000 for k, v in fps.caps().items()}},
            "live_fps": None if ref is None or fps is not None else {
                "appid": self.auto_appid, "target": ref.target, "fps": round(frame_stats(ref.probe.window(1.0))[0], 1)},
            "fps_error": self.fps_error,
            "update": self.updater.state(),
            "limiter": {"appid": self.active, "kind": self.limiter.kind, "fps": self.limiter.fps, "holds": self.limiter.holds(self.probe)},
            "mangohud": {"env": MANGOHUD_ENV, "dir": MANGOHUD_DIR, "wrapper": runs_wrapper()},
        }

    async def save_game(self, appid, cfg):
        appid = str(appid)
        if not appid.isdigit() or not isinstance(cfg, dict):
            raise ValueError("invalid game settings")
        clean = {"enabled": cfg.get("enabled", True) is not False, "cpu": {}}
        if isinstance(cfg.get("name"), str):
            clean["name"] = cfg["name"][:200]
        for key, khz in (cfg.get("cpu") or {}).items():
            if str(key).isdigit() and isinstance(khz, (int, float)):
                clean["cpu"][str(key)] = int(khz)
        for key in ("gpu_max", "gpu_min"):
            if isinstance(cfg.get(key), (int, float)):
                clean[key] = int(cfg[key])
        target = cfg.get("fps_target")
        if isinstance(target, (int, float)) and 10 <= int(target) <= 240:
            clean["fps_target"] = int(target)
        clean["v"] = 3
        clean["cores_off"] = manual_off(cfg)
        if cfg.get("cores_auto") is False:
            clean["cores_auto"] = False
        mode = game_mode(cfg)
        if mode in ("cpu", "both") and "fps_target" not in clean:
            clean["fps_target"] = 30  # the CPU has nothing to aim at without one
        clean["mode"] = mode
        if cfg.get("limiter") in LIMITERS:
            clean["limiter"] = cfg["limiter"]
        if cfg.get("mh_method") in MANGOHUD_METHODS:
            clean["mh_method"] = cfg["mh_method"]
        if untouched(cfg):
            clean["untouched"] = True  # only switched off, or on again
        else:
            # the layer reads it when the game starts and live after: it must exist before the next launch
            try:
                await asyncio.to_thread(write_mangohud_conf, appid, mangohud_fps(clean), mangohud_method(clean))
            except OSError as exc:
                decky.logger.warning(f"mangohud config: {exc}")
        # learned floors are the backend's: keep the stored ones (the panel may hold an older copy)
        learned = (self.games.get(appid) or {}).get("fps_learned")
        if isinstance(learned, dict):
            clean["fps_learned"] = learned
        self.games[appid] = clean
        await asyncio.to_thread(self.store)
        self.fresh = True  # an edit is a fresh apply: the GPU min may go down too
        await asyncio.to_thread(self.tick)
        return await self.get_state()

    async def forget_learned(self, appid):
        game = self.games.get(str(appid))
        if isinstance(game, dict) and game.pop("fps_learned", None) is not None:
            await asyncio.to_thread(self.store)
            if self.active == str(appid):
                self.auto_key = None  # start this game's search over now
                await asyncio.to_thread(self.tick)
        return await self.get_state()

    async def remove_game(self, appid):
        self.games.pop(str(appid), None)
        await asyncio.to_thread(self.store)
        await asyncio.to_thread(self.tick)
        return await self.get_state()

    async def update_state(self):
        return self.updater.state()

    async def update_check(self):
        return await asyncio.to_thread(self.updater.check, True)

    async def update_auto(self, on):
        return await asyncio.to_thread(self.updater.set_auto, on)

    async def update_prepare(self):
        """{"ok": install arguments} or {"error": key}: an exception would reach the panel as a stack trace."""
        try:
            return {"ok": await asyncio.to_thread(self.updater.prepare)}
        except UpdateError as exc:
            decky.logger.warning(f"update: {exc} ({exc.__cause__})")
            return {"error": str(exc)}

    async def update_loop(self):
        await asyncio.sleep(45)  # after a boot the Wi-Fi is not there yet
        while True:
            try:
                await asyncio.to_thread(self.updater.check)
            except Exception as exc:
                decky.logger.error(f"update check: {exc!r}")
            await asyncio.sleep(1800)

    # ---- lifecycle ------------------------------------------------------------------------------------------
    async def _main(self):
        self.games, self.active, self.restore_at = {}, None, None
        try:
            adopt_old_settings()
        except (OSError, ValueError) as exc:
            decky.logger.error(f"old settings: {exc!r}")
        self.load()
        self.updater = Updater()
        self.tracing = "-" in self.updater.installed()
        if migrate(self.games):
            try:
                self.store()
            except OSError as exc:
                decky.logger.warning(f"migrate: {exc}")
        self.core_lock = threading.Lock()
        self.cores, self.meter, self.core_auto = Cores(), CpuMeter(), None
        if os.path.exists(CpuAuto.MARK):
            decky.logger.info("the CPU's minimum clocks were left up: putting them back")
            CpuAuto.free(cpu_policies())
        self.policies, self.soft_key = (), None
        self.auto, self.auto_appid, self.auto_key = None, None, None
        self.fps, self.ref = None, None
        self.scan, self.running = ProcScan(), ()
        self.limiter = FpsLimiter()
        for appid, cfg in self.games.items():
            if str(appid).isdigit() and not untouched(cfg):
                try:
                    write_mangohud_conf(appid, mangohud_fps(cfg), mangohud_method(cfg))
                except OSError as exc:
                    decky.logger.warning(f"mangohud config: {exc}")
        try:
            os.chmod(WRAPPER, 0o755)  # a zip may not keep its mode, and only an executable one is run
        except OSError as exc:
            decky.logger.warning(f"launch.sh: {exc}")
        self.task = asyncio.get_event_loop().create_task(self.loop())
        self.stopped = threading.Event()
        self.auto_thread = threading.Thread(target=self.auto_run, name="epj-auto", daemon=True)
        self.auto_thread.start()
        self.update_task = asyncio.get_event_loop().create_task(self.update_loop())
        try:
            signal.signal(signal.SIGTERM, self.stop_now)
            signal.siginterrupt(signal.SIGTERM, False)
        except ValueError as exc:
            decky.logger.warning(f"stop signal: {exc}")
        decky.logger.info(f"Aparejo ready, {len(self.games)} game(s)")

    def shut(self):
        """Puts back everything this plugin changed, once. False when that was done or begun before."""
        if self.shutting:
            return False
        self.shutting = True
        for task in (self.task, self.update_task):
            if task:
                task.cancel()
        if self.stopped is not None:
            self.stopped.set()
            self.auto_thread.join(1.0)
        self.auto = None
        if self.fps is not None:
            self.fps.close()
        self.fps = None
        self.ref = None
        self.core_auto = None
        if self.probe is not None:
            self.probe.close()
            self.probe = None
        if self.cores is not None:
            with self.core_lock:
                self.cores.apply(())
        if self.active:
            # Don't wait for it: Decky kills a plugin that takes more than a few seconds to unload.
            try:
                subprocess.Popen(RELOAD, env=clean_env(), start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError as exc:
                decky.logger.warning(f"armada-power reload failed: {exc}")
            self.active = None
        for appid in self.games:  # the next start sets them again; if there is none, no game stays locked
            if os.path.exists(mangohud_conf(appid)):
                try:
                    write_mangohud_conf(appid, 0)
                except OSError as exc:
                    decky.logger.warning(f"mangohud config: {exc}")
        decky.logger.info("Aparejo stopped: everything is back as it was")
        return True

    def stop_now(self, *_):
        """SIGTERM, Decky's request to stop. Decky 3.3 closes its connection to the plugin right after it, and its own reader then goes round
        on the closed connection without giving the event loop another turn: _unload is not reached, and five seconds later the plugin is
        killed with the game's clocks still in place. A signal handler is run even so."""
        try:
            if not self.shut():
                return
        except Exception as exc:
            decky.logger.error(f"stop: {exc!r}", exc_info=True)
        os._exit(0)

    async def _unload(self):
        self.shut()
