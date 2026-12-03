#!/usr/bin/env python3
"""Build the sharded SQLite peptide index from the peptide->protein edge TSVs.

  edges/bNNN_pNNN.tsv   (header: peptide<TAB>protein_id, e.g. UniProtKB:A0A001)   --input edges (default)
  parts/bNNN/cNNNNNN.tsv (no header, same two columns; raw output of `peptide_pipeline digest`)   --input parts

Peptides are normalised I->L (mass spec cannot tell I and L apart), so the I- and L-variant rows of the
source collapse to one key. shard = crc32(seq_il) % 256 (identical to SqliteIndex.java).

Stage 1  route : every edge line -> tmp/shard_NNN/<worker>.tsv           (parallel over edge files)
Stage 2  load  : per shard `sort -u` (C locale) -> sorted bulk insert    (parallel over shards)
                 into out/pep_NNN.sqlite  WITHOUT ROWID, PRIMARY KEY (seq, acc)

Usage: build_index.py --edges DIR --out DIR --tmp DIR [--input edges|parts] [--workers 14] [--limit-files N] [--sort-mem 2G]
       (for --input parts, --edges is the generator work dir's parts/ directory)
"""
import argparse, glob, os, shutil, sqlite3, subprocess, sys, time, zlib
from multiprocessing import Pool

SHARDS = 256
PREFIX = "UniProtKB:"


def route(args):
    wid, files, tmp, header = args
    outs = {}
    def fh(s):
        f = outs.get(s)
        if f is None:
            d = os.path.join(tmp, f"shard_{s:03d}")
            os.makedirs(d, exist_ok=True)
            f = outs[s] = open(os.path.join(d, f"w{wid:03d}.tsv"), "w", buffering=1 << 20)
        return f
    n = 0
    for path in files:
        with open(path, "r") as fin:
            if header:
                next(fin, None)  # header line of the edge files
            for line in fin:
                pep, _, prot = line.rstrip("\n").partition("\t")
                if not prot:
                    continue
                il = pep.replace("I", "L")
                if prot.startswith(PREFIX):
                    prot = prot[len(PREFIX):]
                fh(zlib.crc32(il.encode()) % SHARDS).write(f"{il}\t{prot}\n")
                n += 1
    for f in outs.values():
        f.close()
    return n


def load(args):
    s, tmp, out, sort_mem = args
    d = os.path.join(tmp, f"shard_{s:03d}")
    db = os.path.join(out, f"pep_{s:03d}.sqlite")
    files = sorted(glob.glob(os.path.join(d, "w*.tsv")))
    if os.path.exists(db):
        os.remove(db)
    con = sqlite3.connect(db)
    con.execute("PRAGMA journal_mode=OFF"); con.execute("PRAGMA synchronous=OFF")
    con.execute("PRAGMA page_size=8192"); con.execute("PRAGMA cache_size=-262144")
    con.execute("CREATE TABLE pep(seq TEXT NOT NULL, acc TEXT NOT NULL, PRIMARY KEY(seq, acc)) WITHOUT ROWID")
    rows = 0
    if files:
        env = dict(os.environ, LC_ALL="C")
        p = subprocess.Popen(["sort", "-u", "-S", sort_mem, "-T", d, "-t", "\t", "-k1,1", "-k2,2", *files],
                             stdout=subprocess.PIPE, env=env, text=True, bufsize=1 << 20)
        batch = []
        for line in p.stdout:
            a, _, b = line.rstrip("\n").partition("\t")
            batch.append((a, b))
            if len(batch) >= 200000:
                con.executemany("INSERT INTO pep VALUES(?,?)", batch); rows += len(batch); batch.clear()
        if batch:
            con.executemany("INSERT INTO pep VALUES(?,?)", batch); rows += len(batch)
        if p.wait() != 0:
            raise RuntimeError(f"sort failed for shard {s}")
    con.commit(); con.close()
    shutil.rmtree(d, ignore_errors=True)
    return s, rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--edges", required=True); ap.add_argument("--out", required=True)
    ap.add_argument("--tmp", required=True); ap.add_argument("--workers", type=int, default=os.cpu_count())
    ap.add_argument("--limit-files", type=int, default=0); ap.add_argument("--sort-mem", default="2G")
    ap.add_argument("--input", choices=["edges", "parts"], default="edges",
                    help="edges: <dir>/*.tsv with header; parts: <dir>/b*/c*.tsv without header (digest output)")
    a = ap.parse_args()
    pattern = "*.tsv" if a.input == "edges" else os.path.join("b*", "c*.tsv")
    files = sorted(glob.glob(os.path.join(a.edges, pattern)))
    if a.limit_files: files = files[:a.limit_files]
    if not files: sys.exit("no edge files found")
    os.makedirs(a.out, exist_ok=True); os.makedirs(a.tmp, exist_ok=True)
    t0 = time.time()
    chunks = [(i, files[i::a.workers], a.tmp, a.input == "edges") for i in range(a.workers)]
    with Pool(a.workers) as pool:
        total = sum(pool.imap_unordered(route, chunks))
        print(f"[route] {total:,} edges from {len(files)} files in {time.time()-t0:.0f}s", flush=True)
        t1 = time.time(); done = 0; rows = 0
        for s, n in pool.imap_unordered(load, [(s, a.tmp, a.out, a.sort_mem) for s in range(SHARDS)]):
            done += 1; rows += n
            if done % 16 == 0 or done == SHARDS:
                print(f"[load] {done}/{SHARDS} shards, {rows:,} unique (peptide_il, protein) rows, {time.time()-t1:.0f}s", flush=True)
    print(f"done in {time.time()-t0:.0f}s -> {a.out}")


if __name__ == "__main__":
    main()
