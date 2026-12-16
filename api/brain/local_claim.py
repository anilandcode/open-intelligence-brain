import hmac
import threading
import time

_lock = threading.Lock()
_code: str | None = None
_expires_at = 0.0


def register_claim_code(code: str, ttl_seconds: float = 120) -> None:
    global _code, _expires_at
    with _lock:
        _code = code
        _expires_at = time.monotonic() + ttl_seconds


def consume_claim_code(code: str) -> bool:
    global _code, _expires_at
    with _lock:
        if _code is None:
            return False
        if time.monotonic() >= _expires_at:
            _code = None
            _expires_at = 0.0
            return False
        if not hmac.compare_digest(_code.encode("utf-8"), code.encode("utf-8")):
            return False
        _code = None
        _expires_at = 0.0
        return True


def clear_claim_code(code: str | None = None) -> None:
    global _code, _expires_at
    with _lock:
        if _code is not None and (
            code is None or hmac.compare_digest(_code.encode("utf-8"), code.encode("utf-8"))
        ):
            _code = None
            _expires_at = 0.0
