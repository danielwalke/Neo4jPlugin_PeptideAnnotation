#!/usr/bin/env python3
"""Spot-check an index against its source: sample N (peptide, protein) pairs from edge/parts files and
check that each is present in the SQLite shards under I/L normalisation.

Usage: verify_index.py --index DIR --source DIR [--input edges|parts] [--n 2000]
Exit code 1 if any sampled pair is missing.
"""
import argparse, glob, os, random, sqlite3, sys, zlib

ap = argparse.ArgumentParser()
ap.add_argument("--index", required=True); ap.add_argument("--source", required=True)
ap.add_argument("--input", choices=["edges", "parts"], default="edges"); ap.add_argument("--n", type=int, default=2000)
a = ap.parse_args()

pattern = "*.tsv" if a.input == "edges" else os.path.join("b*", "c*.tsv")
files = sorted(glob.glob(os.path.join(a.source, pattern)))
if not files:
    sys.exit("no source files found")
random.seed(0)
pairs = []
for f in random.sample(files, min(len(files), 50)):
    with open(f) as fh:
        if a.input == "edges":
            next(fh, None)
        lines = fh.readlines()
    for l in random.sample(lines, min(len(lines), max(1, a.n // 50))):
        pep, _, prot = l.rstrip("\n").partition("\t")
        pairs.append((pep, prot.removeprefix("UniProtKB:")))
conns, missing = {}, []
for pep, acc in pairs:
    il = pep.replace("I", "L")
    s = zlib.crc32(il.encode()) % 256
    c = conns.get(s) or conns.setdefault(s, sqlite3.connect(f"file:{a.index}/pep_{s:03d}.sqlite?mode=ro", uri=True))
    if not c.execute("SELECT 1 FROM pep WHERE seq=? AND acc=?", (il, acc)).fetchone():
        missing.append((pep, acc))
print(f"checked {len(pairs)} sampled pairs from {len(files)} files: {len(missing)} missing")
for m in missing[:10]:
    print("  missing:", m)
sys.exit(1 if missing else 0)
