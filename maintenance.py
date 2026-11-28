"""Yedekten geri yükleme gibi işlemler sırasında diğer istekleri durduran bakım modu."""
import threading
from contextlib import contextmanager

_state_lock = threading.Lock()
_active = False


def is_active() -> bool:
    """Bakım modunun açık olup olmadığını döner."""
    return _active


@contextmanager
def maintenance_window():
    """Blok süresince bakım modunu açar; aynı anda ikinci bir bakım başlatılamaz.

    Raises:
        RuntimeError: Başka bir bakım işlemi zaten sürüyorsa.
    """
    global _active
    with _state_lock:
        if _active:
            raise RuntimeError("Başka bir bakım işlemi sürüyor")
        _active = True
    try:
        yield
    finally:
        with _state_lock:
            _active = False
