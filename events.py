import json
import queue
import secrets
import threading
import time
from contextlib import contextmanager

import config

MAX_SUBSCRIBERS = config.SSE_MAX_SUBSCRIBERS
SSE_TICKET_TTL_SEC = 30.0
_MAX_ACTIVE_TICKETS = 256

_lock = threading.Lock()
_subscribers: list[queue.Queue] = []
_seq = 0
EVICTED = object()

_ticket_lock = threading.Lock()
_tickets: dict[str, tuple[str, int, float]] = {}


def _purge_expired_tickets_locked(now_mono: float) -> None:
    expired = [k for k, (_, _, exp) in _tickets.items() if exp <= now_mono]
    for k in expired:
        _tickets.pop(k, None)


def issue_ticket(token: str, user_id: int, ttl_sec: float = SSE_TICKET_TTL_SEC) -> str:
    """SSE bağlantısı için 30 saniyelik tek kullanımlık bilet üretir."""
    now_mono = time.monotonic()
    ticket = secrets.token_urlsafe(24)
    with _ticket_lock:
        _purge_expired_tickets_locked(now_mono)
        if len(_tickets) >= _MAX_ACTIVE_TICKETS:
            oldest_key = min(_tickets, key=lambda k: _tickets[k][2])
            _tickets.pop(oldest_key, None)
        _tickets[ticket] = (token, int(user_id), now_mono + float(ttl_sec))
    return ticket


def consume_ticket(ticket: str) -> tuple[str, int] | None:
    """Tek kullanımlık SSE biletini doğrular ve anında tüketir."""
    if not ticket:
        return None
    now_mono = time.monotonic()
    with _ticket_lock:
        _purge_expired_tickets_locked(now_mono)
        entry = _tickets.pop(ticket, None)
    if entry is None:
        return None
    token, user_id, exp = entry
    if exp <= now_mono:
        return None
    return token, user_id


def clear_tickets() -> None:
    with _ticket_lock:
        _tickets.clear()


def publish(event_type: str, session_id: int | None = None, **extra) -> int:
    """Tüm bağlı SSE istemcilerine gerçek zamanlı olay yayınlar."""
    global _seq
    with _lock:
        _seq += 1
        seq_id = _seq
        msg = {
            "seq": seq_id,
            "type": event_type,
            "session_id": session_id,
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            **extra,
        }
        dead: list[queue.Queue] = []
        for q in _subscribers:
            try:
                q.put_nowait(msg)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(msg)
                except Exception:
                    dead.append(q)
        for dq in dead:
            if dq in _subscribers:
                _subscribers.remove(dq)
            try:
                dq.put_nowait(EVICTED)
            except queue.Full:
                try:
                    dq.get_nowait()
                    dq.put_nowait(EVICTED)
                except Exception:
                    pass
    return seq_id


@contextmanager
def subscribe(max_queue: int = 64):
    """SSE akışı için kuyruk aboneliği açar; kapasite doluysa None verir."""
    q: queue.Queue | None = None
    with _lock:
        if len(_subscribers) < MAX_SUBSCRIBERS:
            q = queue.Queue(maxsize=max_queue)
            _subscribers.append(q)
    try:
        yield q
    finally:
        if q is not None:
            with _lock:
                if q in _subscribers:
                    _subscribers.remove(q)


def format_sse(event: str, data: dict, event_id: int | None = None) -> str:
    lines = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event}")
    lines.append(f"data: {json.dumps(data, ensure_ascii=False)}")
    lines.append("")
    lines.append("")
    return "\n".join(lines)
