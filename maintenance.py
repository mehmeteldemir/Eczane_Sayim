"""Yedekten geri yükleme gibi işlemler sırasında aktif istekleri boşaltan bakım modu."""
import threading
import time
from contextlib import contextmanager

_state_cond = threading.Condition(threading.Lock())
_active = False
_in_flight = 0
DEFAULT_DRAIN_TIMEOUT_SEC = 10.0


def is_active() -> bool:
    """Bakım modunun açık olup olmadığını döner."""
    with _state_cond:
        return _active


def try_enter_request() -> bool:
    """Bakım modu kapalıysa atomik olarak aktif istek sayacını artırır."""
    global _in_flight
    with _state_cond:
        if _active:
            return False
        _in_flight += 1
        return True


def active_request_count() -> int:
    """Şu anda işlenmekte olan HTTP istek sayısını döner."""
    with _state_cond:
        return _in_flight


def enter_request() -> None:
    """Yeni bir HTTP isteğinin işlenmeye başladığını kaydeder."""
    global _in_flight
    with _state_cond:
        _in_flight += 1


def exit_request() -> None:
    """Bir HTTP isteğinin tamamlandığını kaydeder ve bekleyen bakım penceresini uyandırır."""
    global _in_flight
    with _state_cond:
        if _in_flight > 0:
            _in_flight -= 1
        if _active and _in_flight <= 1:
            _state_cond.notify_all()


@contextmanager
def maintenance_window(
    drain_timeout: float = DEFAULT_DRAIN_TIMEOUT_SEC,
    *,
    exclude_current_request: bool = False,
):
    """Blok süresince bakım modunu açar; önceki aktif isteklerin bitmesini bekler.

    Raises:
        RuntimeError: Başka bir bakım işlemi zaten sürüyorsa.
    """
    global _active
    target = 1 if exclude_current_request else 0
    with _state_cond:
        if _active:
            raise RuntimeError("Başka bir bakım işlemi sürüyor")
        _active = True
        deadline = time.monotonic() + max(float(drain_timeout), 0.0)
        while _in_flight > target:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _active = False
                _state_cond.notify_all()
                raise RuntimeError("Aktif istekler zamanında tamamlanamadı; geri yükleme iptal edildi")
            _state_cond.wait(timeout=remaining)
    try:
        yield
    finally:
        with _state_cond:
            _active = False
            _state_cond.notify_all()
