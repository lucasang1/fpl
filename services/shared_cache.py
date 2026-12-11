"""Small shared cache using the Upstash Redis REST API."""

import json
import os
import time
from urllib.request import Request, urlopen
from uuid import uuid4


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


def get_or_fetch(key, fetch, cache_seconds, *, force=False):
    lock_key = key + ":lock"
    token = uuid4().hex
    wait_until = time.monotonic() + 20
    while True:
        if not force:
            cached = _command("GET", key)
            if cached is not None:
                return json.loads(cached)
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
        data = fetch()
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
