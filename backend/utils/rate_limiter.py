"""Thread-safe per-user sliding-window rate limiter without external dependencies (Phase 7 Stage 3).

Note: This in-memory limiter tracks timestamps per process. For multi-worker or
multi-instance production deployments, replace with a shared store such as Redis.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
import threading
import time
from typing import Any


@dataclass(frozen=True)
class RateLimitResult:
    """Outcome of a sliding-window rate-limit check."""

    allowed: bool
    remaining: int
    limit: int
    reset_after_seconds: float


class SlidingWindowRateLimiter:
    """Thread-safe per-user sliding-window rate limiter using monotonic timestamps."""

    def __init__(self, max_requests: int = 10, window_seconds: int = 60):
        if isinstance(max_requests, bool) or not isinstance(max_requests, int) or max_requests < 1:
            raise ValueError("max_requests must be a positive integer.")
        if isinstance(window_seconds, bool) or not isinstance(window_seconds, (int, float)) or not math.isfinite(float(window_seconds)) or float(window_seconds) <= 0:
            raise ValueError("window_seconds must be a positive number.")
        self.max_requests = max_requests
        self.window_seconds = float(window_seconds)
        self._lock = threading.Lock()
        self._buckets: dict[int | str, deque[float]] = {}

    @staticmethod
    def _normalize_user_id(user_id: Any) -> int | str:
        if isinstance(user_id, bool) or user_id is None:
            raise ValueError("Invalid user identifier.")
        if isinstance(user_id, int):
            if user_id <= 0:
                raise ValueError("User ID must be a positive integer.")
            return user_id
        if isinstance(user_id, str):
            cleaned = user_id.strip()
            if not cleaned or len(cleaned) > 128 or any(ch.isspace() for ch in cleaned):
                raise ValueError("Invalid user identifier string.")
            return cleaned
        raise ValueError("Unsupported user identifier type.")

    def check_and_record(self, user_id: Any, now: float | None = None) -> RateLimitResult:
        """
        Evaluate whether user_id is within the allowed request rate and record if allowed.
        Never stores user payloads, questions, or credentials.
        """
        key = self._normalize_user_id(user_id)
        if now is None:
            current_ts = time.monotonic()
        else:
            if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(float(now)):
                raise ValueError("Invalid timestamp.")
            current_ts = float(now)

        cutoff = current_ts - self.window_seconds

        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = deque()
                self._buckets[key] = bucket

            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= self.max_requests:
                oldest = bucket[0]
                reset_after = max(0.0, (oldest + self.window_seconds) - current_ts)
                return RateLimitResult(
                    allowed=False,
                    remaining=0,
                    limit=self.max_requests,
                    reset_after_seconds=round(reset_after, 2),
                )

            bucket.append(current_ts)
            remaining = self.max_requests - len(bucket)
            reset_after = max(0.0, (bucket[0] + self.window_seconds) - current_ts)
            return RateLimitResult(
                allowed=True,
                remaining=remaining,
                limit=self.max_requests,
                reset_after_seconds=round(reset_after, 2),
            )

    def reset_user(self, user_id: Any) -> None:
        """Clear recorded timestamps for a single validated user."""
        key = self._normalize_user_id(user_id)
        with self._lock:
            self._buckets.pop(key, None)
