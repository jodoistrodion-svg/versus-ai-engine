import threading
import time
import logging
from dataclasses import dataclass
from enum import Enum
from typing import Dict, Optional, Set, Tuple

logger = logging.getLogger("versus.circuit_breaker")


class CircuitState(str, Enum):
    CLOSED = "closed"       # Normal, healthy
    OPEN = "open"           # Tripped / blocked, requests denied
    HALF_OPEN = "half_open" # Trial state after cooldown


class FailureReason(str, Enum):
    NONE = "none"
    RATE_LIMIT = "rate_limit"             # HTTP 429
    REGIONAL_BLOCK = "regional_block"     # HTTP 403, 451, Geo IP block
    TIMEOUT = "timeout"                   # Connection or read timeout
    SERVER_ERROR = "server_error"         # HTTP 500, 502, 503, 504
    AUTH_ERROR = "auth_error"             # HTTP 401 Invalid Token
    UNKNOWN = "unknown"


@dataclass
class CircuitStats:
    failures: int = 0
    successes: int = 0
    last_failure_time: float = 0.0
    state: CircuitState = CircuitState.CLOSED
    last_reason: FailureReason = FailureReason.NONE
    error_message: str = ""
    retry_after: float = 0.0


class CircuitBreakerManager:
    """
    Manages resilience for all AI providers:
    - Auto-detects 403 / 451 Regional Geo-blocks and shifts traffic to unblocked models
    - Auto-detects 429 Rate Limits and respects Retry-After with exponential backoff
    - Isolates failing providers for a cooldown window
    """

    def __init__(self, failure_threshold: int = 3, recovery_time: float = 60.0):
        self.failure_threshold = failure_threshold
        self.recovery_time = recovery_time
        self.circuits: Dict[str, CircuitStats] = {}
        self._lock = threading.Lock()
        self._half_open_in_flight: Set[str] = set()

    def get_stats(self, slug: str) -> CircuitStats:
        if slug not in self.circuits:
            self.circuits[slug] = CircuitStats()
        return self.circuits[slug]

    def can_execute(self, slug: str) -> bool:
        """Determines if the provider circuit allows an execution attempt."""
        with self._lock:
            stats = self.get_stats(slug)
            now = time.time()

            if stats.state == CircuitState.CLOSED:
                return True

            if stats.state == CircuitState.OPEN:
                cooldown = max(self.recovery_time, stats.retry_after)
                if now - stats.last_failure_time > cooldown:
                    stats.state = CircuitState.HALF_OPEN
                    self._half_open_in_flight.add(slug)
                    logger.info(f"[{slug}] Circuit transitioning to HALF_OPEN for single test probe.")
                    return True
                return False

            # In HALF_OPEN, allow only ONE in-flight trial call at a time
            if slug in self._half_open_in_flight:
                return False
            self._half_open_in_flight.add(slug)
            return True

    def record_success(self, slug: str):
        with self._lock:
            self._half_open_in_flight.discard(slug)
            stats = self.get_stats(slug)
            stats.successes += 1
            stats.failures = 0
            stats.state = CircuitState.CLOSED
            stats.last_reason = FailureReason.NONE
            stats.error_message = ""
            stats.retry_after = 0.0

    def record_failure(
        self,
        slug: str,
        status_code: Optional[int] = None,
        error_text: str = "",
        retry_after: Optional[float] = None
    ) -> FailureReason:
        with self._lock:
            was_half_open = self.get_stats(slug).state == CircuitState.HALF_OPEN
            self._half_open_in_flight.discard(slug)
            stats = self.get_stats(slug)
            stats.failures += 1
            stats.last_failure_time = time.time()
            stats.error_message = error_text

            # 1. Detect Regional / Geo-blocks
            if status_code in (403, 451) or any(
                x in error_text.lower()
                for x in ["region", "country", "location", "not available in your", "geoblock", "restricted", "cf-ray"]
            ):
                stats.last_reason = FailureReason.REGIONAL_BLOCK
                stats.state = CircuitState.OPEN
                stats.retry_after = 600.0
                logger.warning(f"[{slug}] REGIONAL BLOCK DETECTED (HTTP {status_code}). Tripped circuit for 600s.")
                return FailureReason.REGIONAL_BLOCK

            # 2. Detect Rate Limits (429)
            if status_code == 429 or "rate limit" in error_text.lower() or "quota" in error_text.lower():
                stats.last_reason = FailureReason.RATE_LIMIT
                stats.state = CircuitState.OPEN
                stats.retry_after = float(retry_after) if retry_after else 60.0
                logger.warning(f"[{slug}] RATE LIMIT (HTTP 429). Cooldown: {stats.retry_after}s.")
                return FailureReason.RATE_LIMIT

            # 3. Detect Auth errors (401)
            if status_code == 401 or "unauthorized" in error_text.lower() or "invalid api key" in error_text.lower():
                stats.last_reason = FailureReason.AUTH_ERROR
                stats.state = CircuitState.OPEN
                stats.retry_after = 3600.0
                logger.error(f"[{slug}] AUTH ERROR (HTTP 401). Invalid key, disabled.")
                return FailureReason.AUTH_ERROR

            # 4. Server Errors (5xx), Timeouts, Unknown -> re-trip immediately if probe failed in HALF_OPEN
            reason = FailureReason.UNKNOWN
            if status_code and 500 <= status_code < 600:
                reason = FailureReason.SERVER_ERROR
            elif "timeout" in error_text.lower():
                reason = FailureReason.TIMEOUT

            stats.last_reason = reason
            if was_half_open or stats.failures >= self.failure_threshold:
                stats.state = CircuitState.OPEN
                stats.retry_after = float(retry_after) if retry_after else self.recovery_time
            return reason

    def get_all_statuses(self) -> Dict[str, dict]:
        return {
            slug: {
                "state": stats.state.value,
                "failures": stats.failures,
                "successes": stats.successes,
                "last_reason": stats.last_reason.value,
                "last_error": stats.error_message[:100] if stats.error_message else None,
            }
            for slug, stats in self.circuits.items()
        }


# Global instance
circuit_breaker = CircuitBreakerManager()
