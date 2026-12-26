"""Measure HTTP transport overhead using a read-only unmatched GET route."""
import argparse
import http.client
import json
import statistics
import ssl
import time

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--https", action="store_true")
    args = parser.parse_args()
    connection = (http.client.HTTPSConnection("127.0.0.1", args.port, timeout=5, context=ssl._create_unverified_context()) if args.https else http.client.HTTPConnection("127.0.0.1", args.port, timeout=5))
    times = []
    statuses = set()
    try:
        for i in range(110):
            start = time.perf_counter()
            connection.request("GET", "/__native_r0_probe__")
            response = connection.getresponse()
            response.read()
            elapsed = (time.perf_counter() - start) * 1000
            statuses.add(response.status)
            if i >= 10:
                times.append(elapsed)
        ordered = sorted(times)
        print(json.dumps({"samples": len(times), "statuses": sorted(statuses),
            "median_ms": statistics.median(times), "p95_ms": ordered[94],
            "p99_ms": ordered[98], "max_ms": max(times),
            "scope": "loopback unmatched GET; not gameplay latency"}, indent=2))
    finally:
        connection.close()

if __name__ == "__main__":
    main()
