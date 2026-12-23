#!/usr/bin/env python3
"""Poll the application name and report which region answers, to measure a failover from the user's side.

Usage: watch_failover.py http://app.example.com [--interval 5] [--duration 1200]

Run it, then start the outage with scripts/simulate_outage.sh. The summary shows when answers stopped,
when the secondary region started answering, and how long the gap was. Resolver caching means each client
sees the switch up to the record TTL later than the health check decision.
"""
import argparse
import json
import time
import urllib.error
import urllib.request


def summarise(samples):
    """samples: list of (seconds, region or None). Returns a dict describing the failover."""
    first_region = next((r for _, r in samples if r), None)
    result = {"first_region": first_region, "first_failure": None, "recovered_in": None,
              "outage_seconds": None, "failover_seconds": None, "switches": []}
    last = None
    for t, region in samples:
        if region and last and region != last:
            result["switches"].append((t, last, region))
        if region:
            last = region
    failure = next((t for t, r in samples if r is None and any(x for _, x in samples if x) and t >= _first_ok(samples)), None)
    if failure is None:
        return result
    result["first_failure"] = failure
    for t, region in samples:
        if t > failure and region:
            result["recovered_in"] = region
            result["outage_seconds"] = round(t - failure, 1)
            break
    other = next((t for t, region in samples if t > failure and region and region != first_region), None)
    if other is not None:
        result["failover_seconds"] = round(other - failure, 1)
    return result


def _first_ok(samples):
    return next((t for t, r in samples if r), float("inf"))


def probe(base):
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/info", timeout=4) as res:
            return json.loads(res.read()).get("region")
    except (urllib.error.URLError, OSError, ValueError):
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--interval", type=float, default=5)
    ap.add_argument("--duration", type=float, default=1200)
    args = ap.parse_args()
    samples, start = [], time.time()
    try:
        while time.time() - start < args.duration:
            now = round(time.time() - start, 1)
            region = probe(args.url)
            samples.append((now, region))
            print(f"{now:7.1f}s  {region or 'NO ANSWER'}", flush=True)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        pass
    print(json.dumps(summarise(samples), indent=2))


if __name__ == "__main__":
    main()
