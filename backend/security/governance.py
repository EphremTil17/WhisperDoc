import ipaddress
import os
import time
from typing import Tuple

from logging_config import log

# --- Configuration ---
IDLE_TIMEOUT_SECONDS = int(os.getenv("IDLE_TIMEOUT_SECONDS", "375"))
HANDSHAKE_TIMEOUT_SECONDS = int(os.getenv("HANDSHAKE_TIMEOUT_SECONDS", "15"))
NO_AUDIO_GRACE_SECONDS = int(os.getenv("NO_AUDIO_GRACE_SECONDS", "360"))

BAN_FAILURE_THRESHOLD = int(os.getenv("BAN_FAILURE_THRESHOLD", "5"))
BAN_FAILURE_WINDOW_SECONDS = int(os.getenv("BAN_FAILURE_WINDOW_SECONDS", "60"))
BAN_DURATION_SECONDS = int(os.getenv("BAN_DURATION_SECONDS", "300"))
# A ban that starts within a day of the previous one ending lasts twice as
# long, up to this ceiling, so a patient guesser gets a few dozen tries a day
# instead of 5 every 5 minutes.
BAN_MAX_SECONDS = int(os.getenv("BAN_MAX_SECONDS", "86400"))
_STRIKE_MEMORY_SECONDS = 86400

FLOOD_ATTEMPT_THRESHOLD = int(os.getenv("FLOOD_ATTEMPT_THRESHOLD", "50"))
FLOOD_ATTEMPT_WINDOW_SECONDS = int(os.getenv("FLOOD_ATTEMPT_WINDOW_SECONDS", "60"))
FLOOD_BAN_SECONDS = int(os.getenv("FLOOD_BAN_SECONDS", "60"))

MAX_CONNECTIONS = int(os.getenv("MAX_CONNECTIONS", "10"))


def client_key(ip: str) -> str:
    """The unit a client is tracked and banned by: its IPv4 address, or its
    IPv6 /64. One subscriber holds a whole /64 (2^64 addresses), so keying
    IPv6 by address would let a guesser step past every ban."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if address.version == 6:
        if address.ipv4_mapped:
            return str(address.ipv4_mapped)
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return ip


class SecurityGovernance:
    """Handles client tracking, bans, and rate limiting, per client_key()."""

    def __init__(self):
        self.failure_tracker = {}  # client -> [timestamps of violations]
        self.attempt_tracker = {}  # client -> [timestamps of all connections]
        self.ban_tracker = {}  # client -> timestamp_until
        self.strike_tracker = {}  # client -> (failure bans so far, last ban ends at)

    def is_ip_banned(self, ip: str) -> Tuple[bool, int]:
        """Returns (is_banned, remaining_seconds)."""
        ip = client_key(ip)
        ban_until = self.ban_tracker.get(ip)
        if ban_until:
            now = time.time()
            if now < ban_until:
                return True, int(ban_until - now)
            else:
                del self.ban_tracker[ip]
                if ip in self.attempt_tracker:
                    del self.attempt_tracker[ip]
                if ip in self.failure_tracker:
                    del self.failure_tracker[ip]
        return False, 0

    def record_connection_attempt(self, ip: str):
        ip = client_key(ip)
        now = time.time()
        attempts = self.attempt_tracker.get(ip, [])
        attempts = [t for t in attempts if now - t < FLOOD_ATTEMPT_WINDOW_SECONDS]
        attempts.append(now)
        # Prevent memory growth: Keep only what we need to verify the threshold
        self.attempt_tracker[ip] = attempts[-(FLOOD_ATTEMPT_THRESHOLD + 1) :]

        if len(attempts) > FLOOD_ATTEMPT_THRESHOLD:
            log.error(
                f"IP {ip} flagged for Connection Spamming. Banning for {FLOOD_BAN_SECONDS}s."
            )
            self.ban_tracker[ip] = now + FLOOD_BAN_SECONDS

    def record_protocol_violation(self, ip: str):
        ip = client_key(ip)
        now = time.time()
        failures = self.failure_tracker.get(ip, [])
        failures = [t for t in failures if now - t < BAN_FAILURE_WINDOW_SECONDS]
        failures.append(now)
        # Prevent memory growth: Keep only what we need to verify the threshold
        self.failure_tracker[ip] = failures[-(BAN_FAILURE_THRESHOLD + 1) :]

        if len(failures) >= BAN_FAILURE_THRESHOLD:
            strikes, last_ban_end = self.strike_tracker.get(ip, (0, now))
            if now - last_ban_end >= _STRIKE_MEMORY_SECONDS:
                strikes = 0
            strikes += 1
            duration = min(BAN_DURATION_SECONDS * 2 ** (strikes - 1), BAN_MAX_SECONDS)
            self.strike_tracker[ip] = (strikes, now + duration)
            log.error(
                f"IP {ip} exceeded failure threshold ({BAN_FAILURE_THRESHOLD} in {BAN_FAILURE_WINDOW_SECONDS}s). Banning for {duration}s (ban {strikes} in a row)."
            )
            self.ban_tracker[ip] = now + duration
            # The next ban needs a fresh run of failures, not one more.
            self.failure_tracker.pop(ip, None)

    def clear_old_trackers(self):
        now = time.time()
        self.failure_tracker = {
            ip: ts for ip, ts in self.failure_tracker.items() if now - ts[-1] < 3600
        }
        self.attempt_tracker = {
            ip: ts for ip, ts in self.attempt_tracker.items() if now - ts[-1] < 3600
        }
        # Expired bans are otherwise only dropped when that IP connects again.
        self.ban_tracker = {
            ip: until for ip, until in self.ban_tracker.items() if until > now
        }
        self.strike_tracker = {
            ip: strike
            for ip, strike in self.strike_tracker.items()
            if now - strike[1] < _STRIKE_MEMORY_SECONDS
        }
