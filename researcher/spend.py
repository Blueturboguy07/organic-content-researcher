"""Append-only spend ledger in micro-USD (1 USD = 1_000_000). Shared by threads and processes."""
import contextlib, json, os, threading, time, uuid
from .util import now

try:
    import fcntl
except ImportError:
    fcntl = None

try:
    import msvcrt
except ImportError:
    msvcrt = None

_locks_guard = threading.Lock()
_path_locks = {}

APIFY_COST_MICROS = {
    "instagram_per_item": 2_600,
    "instagram_reel_per_item": 2_600,
    "tiktok_per_item": 5_000,
}


class SpendLimit(RuntimeError):
    pass


class NotCharged(RuntimeError):
    """The provider took no money. `floor_micros`: the charge limit it asks for, when the limit was the problem."""
    floor_micros = None


def _check_int(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")


def _path_lock(path):
    with _locks_guard:
        lock = _path_locks.get(path)
        if lock is None:
            lock = threading.Lock()
            _path_locks[path] = lock
        return lock


def _flock(f):
    if fcntl is not None:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
    elif msvcrt is not None:
        f.seek(0)
        while True:
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
                return
            except OSError:
                time.sleep(0.01)


def _funlock(f):
    if fcntl is not None:
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    elif msvcrt is not None:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def _parse(raw):
    if not raw:
        return {}
    if not raw.endswith(b"\n"):
        raise SpendLimit("ledger has a torn last line")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as ex:
        raise SpendLimit(f"ledger is not valid UTF-8: {ex}") from None
    state = {}
    for line in text[:-1].split("\n"):
        try:
            rec = json.loads(line)
        except ValueError as ex:
            raise SpendLimit(f"corrupt ledger line: {ex}") from None
        if not isinstance(rec, dict):
            raise SpendLimit("corrupt ledger line: expected object")
        op, rid, micros = rec.get("op"), rec.get("id"), rec.get("micros")
        if not isinstance(rid, str) or not rid:
            raise SpendLimit("corrupt ledger line: bad id")
        if isinstance(micros, bool) or not isinstance(micros, int) or micros < 0:
            raise SpendLimit("corrupt ledger line: bad micros")
        if op == "reserve":
            if rid in state:
                raise SpendLimit("corrupt ledger line: duplicate reserve")
            state[rid] = [micros, None]
        elif op == "settle":
            if rid not in state or state[rid][1] is not None:
                raise SpendLimit("corrupt ledger line: invalid settle")
            state[rid][1] = micros
        else:
            raise SpendLimit("corrupt ledger line: unknown op")
    return state


def _append(f, rec):
    line = (json.dumps(rec, separators=(",", ":")) + "\n").encode("utf-8")
    f.seek(0, os.SEEK_END)
    view = memoryview(line)
    while view:
        n = f.write(view)
        view = view[n:]
    f.flush()
    os.fsync(f.fileno())


class Ledger:
    def __init__(self, path, total_cap_micros, run_cap_micros=None):
        _check_int(total_cap_micros, "total_cap_micros")
        if run_cap_micros is not None:
            _check_int(run_cap_micros, "run_cap_micros")
        self.path = os.path.abspath(os.fspath(path))
        self.total_cap_micros = total_cap_micros
        self.run_cap_micros = run_cap_micros
        self._own_rids = set()

    @contextlib.contextmanager
    def _locked(self):
        with _path_lock(self.path):
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(self.path, "a+b", buffering=0) as f:
                _flock(f)
                try:
                    yield f
                finally:
                    _funlock(f)

    def _read(self, f):
        f.seek(0)
        return _parse(f.read())

    def _totals(self, state):
        committed = sum(s if s is not None else r for r, s in state.values())
        spent = sum(s for _, s in state.values() if s is not None)
        own = sum(s if s is not None else r for rid, (r, s) in state.items() if rid in self._own_rids)
        return committed, spent, own

    def committed(self) -> int:
        with self._locked() as f:
            return self._totals(self._read(f))[0]

    def spent(self) -> int:
        with self._locked() as f:
            return self._totals(self._read(f))[1]

    def remaining(self) -> int:
        with self._locked() as f:
            committed = self._totals(self._read(f))[0]
            return max(0, self.total_cap_micros - committed)

    def reserve(self, max_micros, note="") -> str:
        _check_int(max_micros, "max_micros")
        clean_note = str(note or "")[:200]
        with self._locked() as f:
            state = self._read(f)
            committed, _, own = self._totals(state)
            if committed + max_micros > self.total_cap_micros:
                raise SpendLimit(f"total spend limit reached ({committed} + {max_micros} > {self.total_cap_micros})")
            if self.run_cap_micros is not None and own + max_micros > self.run_cap_micros:
                raise SpendLimit(f"run spend limit reached ({own} + {max_micros} > {self.run_cap_micros})")
            rid = uuid.uuid4().hex
            _append(f, {"op": "reserve", "id": rid, "micros": max_micros, "at": now(), "note": clean_note})
            self._own_rids.add(rid)
            return rid

    def settle(self, rid, charge_micros):
        _check_int(charge_micros, "charge_micros")
        if not isinstance(rid, str) or not rid:
            raise ValueError("rid must be a non-empty string")
        with self._locked() as f:
            state = self._read(f)
            if rid not in state:
                raise ValueError(f"unknown reservation id: {rid}")
            if state[rid][1] is not None:
                raise ValueError(f"reservation already settled: {rid}")
            _append(f, {"op": "settle", "id": rid, "micros": charge_micros, "at": now()})


def paid_call(ledger, max_micros, fn, note=""):
    rid = ledger.reserve(max_micros, note=note)
    try:
        result, charge_micros = fn()
    except NotCharged:
        ledger.settle(rid, 0)
        raise
    ledger.settle(rid, charge_micros)
    return result
