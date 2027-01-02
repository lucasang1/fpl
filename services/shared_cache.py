"""Small shared cache using the Upstash Redis REST API."""

import json
import os
import time
from threading import Lock
from urllib.request import Request, urlopen
from uuid import uuid4

SEASON_CACHE_SECONDS = 400 * 24 * 60 * 60
RETRY_SECONDS = 15
_once_cache = {}
_once_locks = {}
_once_lock = Lock()


def get_once(key, fetch):
    """Keep successful GW resources across refreshes; retry failures slowly."""
    if configured():
        return get_or_fetch(
            key, fetch, lambda _: SEASON_CACHE_SECONDS, retry_seconds=RETRY_SECONDS
        )

    with _once_lock:
        lock = _once_locks.setdefault(key, Lock())
    with lock:
        cached = _once_cache.get(key)
        if cached and time.monotonic() < cached[2]:
            data, error, _ = cached
            if error is not None:
                raise RuntimeError(error)
            return data
        try:
            data = fetch()
        except Exception as error:
            _once_cache[key] = (None, str(error), time.monotonic() + RETRY_SECONDS)
            raise
        _once_cache[key] = (data, None, time.monotonic() + SEASON_CACHE_SECONDS)
        return data


def configured() -> bool:
    return bool(os.getenv("UPSTASH_REDIS_REST_URL"))


def _command(*args):
    request = Request(
        os.environ["UPSTASH_REDIS_REST_URL"].rstrip("/"),
        data=json.dumps(args).encode(),
        headers={
            "Authorization": f"Bearer {os.environ['UPSTASH_REDIS_REST_TOKEN']}",
            "Content-Type": "application/json",
        },
    )
    with urlopen(request, timeout=3) as response:
        result = json.load(response)
    if "error" in result:
        raise RuntimeError("Shared cache command failed")
    return result["result"]


def get_or_fetch(key, fetch, cache_seconds, *, force=False, retry_seconds=0):
    lock_key = key + ":lock"
    token = uuid4().hex
    wait_until = time.monotonic() + 20

    def check_error():
        if retry_seconds:
            error = _command("GET", key + ":error")
            if error is not None:
                raise RuntimeError(error)

    while True:
        if not force:
            cached = _command("GET", key)
            if cached is not None:
                return json.loads(cached)
        check_error()
        # Longer than the Vercel function's 30-second maximum lifetime.
        if _command("SET", lock_key, token, "NX", "EX", 60):
            break
        if time.monotonic() >= wait_until:
            raise TimeoutError("Standings are being refreshed; please retry shortly")
        time.sleep(0.5)

    try:
        # Another instance may have populated the cache before we got the lock.
        cached = None if force else _command("GET", key)
        if cached is not None:
            return json.loads(cached)
        check_error()
        try:
            data = fetch()
        except Exception as error:
            if retry_seconds:
                _command("SET", key + ":error", str(error), "EX", retry_seconds)
            raise
        # Publish only if we still own the lock.
        _command(
            "EVAL",
            "if redis.call('GET', KEYS[2]) == ARGV[1] then "
            "return redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[3]) end",
            2, key, lock_key, token, json.dumps(data), cache_seconds(data),
        )
        return data
    finally:
        _command(
            "EVAL",
            "if redis.call('GET', KEYS[1]) == ARGV[1] then "
            "return redis.call('DEL', KEYS[1]) end",
            1, lock_key, token,
        )
