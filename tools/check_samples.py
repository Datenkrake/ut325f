#!/usr/bin/env python3
"""Look at the samples of the app log: the rate and the bursts.

The USB link does not deliver one frame per second - the frames come in
bursts.  This script shows what the log says about it, so the difference
between "the meter sends them in bursts" and "the app loses them" is
visible.

Usage:
    python3 tools/check_samples.py [samples.csv]
"""
import csv
import os
import sys
from collections import Counter


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "data/samples.csv"
    if not os.path.exists(path):
        print("%s does not exist" % path)
        return 1
    rows = list(csv.DictReader(open(path)))
    print("%s: %d rows" % (path, len(rows)))

    for transport in sorted({r["transport"] for r in rows}):
        ts = [float(r["timestamp"]) for r in rows if r["transport"] == transport]
        if len(ts) < 10:
            continue
        bursts = []
        for t in ts:
            if bursts and abs(t - bursts[-1][0]) < 0.001:
                bursts[-1].append(t)
            else:
                bursts.append([t])
        sizes = Counter(len(b) for b in bursts)
        starts = [b[0] for b in bursts]
        gaps = [round(b - a, 3) for a, b in zip(starts, starts[1:], strict=False)]
        print("\n%s: %d samples in %d bursts over %.0f s"
              % (transport, len(ts), len(bursts), ts[-1] - ts[0]))
        print("  the burst sizes: %s" % sizes.most_common(6))
        print("  the gaps between the bursts: %s" % Counter(gaps).most_common(6))
        if transport == "usb" and bursts:
            big = max(bursts, key=len)
            first = ts.index(big[0])
            print("  the biggest burst has %d samples:" % len(big))
            for i in range(first, min(first + len(big), len(rows))):
                row = [r for r in rows if r["transport"] == transport][i]
                print("    %s ch1=%s ch2=%s ch3=%s ch4=%s"
                      % (row["timestamp"], row["ch1"], row["ch2"], row["ch3"], row["ch4"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
