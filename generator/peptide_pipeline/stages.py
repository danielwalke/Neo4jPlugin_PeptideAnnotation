"""Pipeline stages: plan -> digest -> group -> (load-nodes -> create-index -> load-edges) -> verify.

Dedup design (details in IMPLEMENTATION.md): every (peptide, protein) pair is routed to bucket
crc32(peptide) % N, so all occurrences of one peptide sequence end up in the same bucket and can be
de-duplicated there with a small in-memory set. No global hashmap is ever held in RAM.
"""
import json
import os
import shlex
import subprocess
import time
import zlib
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from dataclasses import asdict

from .config import Config
from .digest import digest_tryptic
from .neo4j_http import Neo4jHTTP

HI = "\uffff"  # sorts after every protein id
TOTAL_PROTEINS_WITH_SEQ = 149_810_139  # MATCH (n:Protein) WHERE n.sequence IS NOT NULL RETURN count(n)

PAGE_Q = ("MATCH (p:Protein) WHERE p.id > $lo AND p.id <= $hi AND p.sequence IS NOT NULL "
          "RETURN p.id AS id, p.sequence AS seq ORDER BY p.id LIMIT $n")


def bucket_of(peptide: str, n: int) -> int:
    return zlib.crc32(peptide.encode()) % n   # crc32 is stable across runs (unlike hash())


def _client(p):
    return Neo4jHTTP(p["http_url"], p["database"], p["auth"])


def _write_atomic(path, data, mode="wb"):
    tmp = f"{path}.tmp"
    with open(tmp, mode) as fh:
        fh.write(data)
    os.replace(tmp, path)


def _marker(cfg, stage, name, payload=None):
    d = cfg.state_dir / stage
    d.mkdir(parents=True, exist_ok=True)
    _write_atomic(d / f"{name}.done", json.dumps(payload or {}), "w")


def _is_done(cfg, stage, name):
    return (cfg.state_dir / stage / f"{name}.done").exists()


def _read_marker(cfg, stage, name):
    return json.loads((cfg.state_dir / stage / f"{name}.done").read_text())


def load_plan(cfg: Config) -> dict:
    plan = json.loads(cfg.plan_file.read_text())
    for k in ("buckets", "missed", "min_len", "max_len", "label", "rel_type"):
        setattr(cfg, k, plan["params"][k])  # later stages must use the planned parameters
    return plan


def params_dict(cfg: Config) -> dict:
    d = asdict(cfg)
    d["work_dir"] = str(cfg.work_dir)
    return d


# ----------------------------------------------------------------------------- plan
def plan(cfg: Config, max_proteins: int = 0):
    """Split the Protein id space into consecutive ranges of ~chunk_proteins proteins."""
    cfg.work_dir.mkdir(parents=True, exist_ok=True)
    client = Neo4jHTTP(cfg.http_url, cfg.database, cfg.auth)
    chunks, lo, total = [], "", 0
    while True:
        size = cfg.chunk_proteins
        if max_proteins:
            size = min(size, max_proteins - total)
            if size <= 0:
                break
        rows = client.query("MATCH (p:Protein) WHERE p.id > $lo RETURN p.id ORDER BY p.id SKIP $n LIMIT 1",
                            {"lo": lo, "n": size - 1})
        if not rows:
            chunks.append({"idx": len(chunks), "lo": lo, "hi": HI})
            break
        hi = rows[0][0]
        chunks.append({"idx": len(chunks), "lo": lo, "hi": hi})
        lo, total = hi, total + size
        if len(chunks) % 50 == 0:
            print(f"planned {len(chunks)} chunks ...", flush=True)
    _write_atomic(cfg.plan_file, json.dumps({"params": params_dict(cfg), "chunks": chunks}, indent=1), "w")
    print(f"plan: {len(chunks)} chunks of ~{cfg.chunk_proteins} proteins -> {cfg.plan_file}")


# ----------------------------------------------------------------------------- digest
def progress_counter(done: int, t0: float, done_at_start: int = 0, total: int = TOTAL_PROTEINS_WITH_SEQ) -> str:
    """Progress line for the protein batches: percent, proteins done/total, rate and ETA.

    done: proteins digested so far (including those of chunks finished in earlier runs);
    done_at_start: the part of `done` that was already finished before this run (excluded from the rate)."""
    pct = 100 * done / total
    rate = (done - done_at_start) / max(time.time() - t0, 1e-9)
    eta = (total - done) / rate if rate > 0 else float("inf")
    eta_s = "?" if eta == float("inf") else f"{int(eta // 3600)}h{int(eta % 3600 // 60):02d}m"
    return f"[{pct:6.2f}%] {done:,}/{total:,} proteins | {rate:,.0f} proteins/s | ETA {eta_s}"


def _chunk_files(cfg, idx, buckets):
    for b in range(buckets):
        yield cfg.parts_dir / f"b{b:03d}" / f"c{idx:06d}.tsv"


def process_chunk(task):
    p, idx, lo, hi = task
    t0 = time.time()
    client, n = _client(p), p["buckets"]
    bufs = [bytearray() for _ in range(n)]
    crc, proteins, pairs = zlib.crc32, 0, 0
    while True:
        rows = client.query(PAGE_Q, {"lo": lo, "hi": hi, "n": p["page_size"]})
        for pid, seq in rows:
            seq = (seq or "").strip()
            if not seq:
                continue
            proteins += 1
            tail = f"\t{pid}\n".encode()
            for pep in digest_tryptic(seq, p["missed"], p["min_len"], p["max_len"]):  # set: per-protein dedup
                pb = pep.encode()
                buf = bufs[crc(pb) % n]
                buf += pb
                buf += tail
                pairs += 1
        if len(rows) < p["page_size"]:
            break
        lo = rows[-1][0]
    parts = os.path.join(p["work_dir"], "parts")
    for b, buf in enumerate(bufs):
        if buf:
            d = os.path.join(parts, f"b{b:03d}")
            os.makedirs(d, exist_ok=True)
            _write_atomic(os.path.join(d, f"c{idx:06d}.tsv"), bytes(buf))
    return idx, {"proteins": proteins, "pairs": pairs, "seconds": round(time.time() - t0, 1)}


def digest(cfg: Config):
    plan_ = load_plan(cfg)
    todo = []
    for c in plan_["chunks"]:
        if _is_done(cfg, "digest", f"c{c['idx']:06d}"):
            continue
        for f in _chunk_files(cfg, c["idx"], cfg.buckets):  # drop leftovers of an interrupted chunk
            for g in (f, f.with_name(f.name + ".tmp")):
                if g.exists():
                    g.unlink()
        todo.append((params_dict(cfg), c["idx"], c["lo"], c["hi"]))
    print(f"digest: {len(todo)} of {len(plan_['chunks'])} chunks to do, {cfg.workers} workers", flush=True)
    t0 = time.time()
    done_p = start_p = sum(_read_marker(cfg, "digest", f"c{c['idx']:06d}")["proteins"]
                           for c in plan_["chunks"] if _is_done(cfg, "digest", f"c{c['idx']:06d}"))
    with ProcessPoolExecutor(cfg.workers) as ex:
        for idx, stats in ex.map(process_chunk, todo):
            _marker(cfg, "digest", f"c{idx:06d}", stats)
            done_p += stats["proteins"]
            print(f"chunk {idx} done: {stats['proteins']} proteins, {stats['pairs']} pairs "
                  f"{progress_counter(done_p, t0, start_p)}", flush=True)


# ----------------------------------------------------------------------------- group
def process_bucket(task):
    p, b = task
    t0 = time.time()
    out = os.path.join(p["work_dir"], "out")
    os.makedirs(os.path.join(out, "nodes"), exist_ok=True)
    os.makedirs(os.path.join(out, "edges"), exist_ok=True)
    pdir = os.path.join(p["work_dir"], "parts", f"b{b:03d}")
    distinct, pairs, edge_files, rows_in_file, fh = set(), 0, [], 0, None
    try:
        for name in sorted(os.listdir(pdir)) if os.path.isdir(pdir) else []:
            if not name.endswith(".tsv"):
                continue
            with open(os.path.join(pdir, name), "r") as f:
                data = f.read()
            lines = data.splitlines()
            distinct.update(l.split("\t", 1)[0] for l in lines)
            if fh is None or rows_in_file >= p["edge_file_rows"]:
                if fh:
                    fh.close()
                    os.replace(fh.name, fh.name[:-4])
                ename = os.path.join(out, "edges", f"b{b:03d}_p{len(edge_files):03d}.tsv")
                edge_files.append(os.path.basename(ename))
                fh = open(ename + ".tmp", "w")
                fh.write("peptide\tprotein_id\n")
                rows_in_file = 0
            fh.write(data)   # chunk files are in protein-id order, so edges stay protein-ordered
            rows_in_file += len(lines)
            pairs += len(lines)
    finally:
        if fh:
            fh.close()
            os.replace(fh.name, fh.name[:-4])
    n = p["buckets"]
    bad = [s for s in distinct if bucket_of(s, n) != b]
    if bad:
        raise RuntimeError(f"bucket {b}: {len(bad)} peptides hash elsewhere, e.g. {bad[0]}")
    nodes = os.path.join(out, "nodes", f"b{b:03d}.tsv")
    with open(nodes + ".tmp", "w") as nf:
        nf.write("sequence\tlength\n")
        nf.writelines(f"{s}\t{len(s)}\n" for s in sorted(distinct))
    os.replace(nodes + ".tmp", nodes)
    return b, {"pairs": pairs, "distinct": len(distinct), "edge_files": edge_files,
               "seconds": round(time.time() - t0, 1)}


def group(cfg: Config):
    plan_ = load_plan(cfg)
    missing = [c["idx"] for c in plan_["chunks"] if not _is_done(cfg, "digest", f"c{c['idx']:06d}")]
    if missing:
        raise SystemExit(f"digest stage incomplete ({len(missing)} chunks missing, e.g. {missing[:5]})")
    todo = [(params_dict(cfg), b) for b in range(cfg.buckets) if not _is_done(cfg, "group", f"b{b:03d}")]
    print(f"group: {len(todo)} of {cfg.buckets} buckets to do", flush=True)
    with ProcessPoolExecutor(cfg.workers) as ex:
        for b, st in ex.map(process_bucket, todo):
            _marker(cfg, "group", f"b{b:03d}", st)
            ratio = st["pairs"] / max(1, st["distinct"])
            print(f"bucket {b}: {st['pairs']} pairs -> {st['distinct']} distinct peptides "
                  f"(x{ratio:.2f} duplicates removed)", flush=True)


def stats(cfg: Config):
    plan_ = load_plan(cfg)
    dg = [_read_marker(cfg, "digest", f"c{c['idx']:06d}") for c in plan_["chunks"]
          if _is_done(cfg, "digest", f"c{c['idx']:06d}")]
    gr = [_read_marker(cfg, "group", f"b{b:03d}") for b in range(cfg.buckets) if _is_done(cfg, "group", f"b{b:03d}")]
    print(f"chunks digested: {len(dg)}/{len(plan_['chunks'])}  proteins: {sum(s['proteins'] for s in dg):,}  "
          f"pairs: {sum(s['pairs'] for s in dg):,}")
    if gr:
        pairs, dist = sum(s["pairs"] for s in gr), sum(s["distinct"] for s in gr)
        print(f"buckets grouped: {len(gr)}/{cfg.buckets}  edges: {pairs:,}  distinct peptides: {dist:,}  "
              f"(avg {pairs / max(1, dist):.2f} proteins per peptide)")


# ----------------------------------------------------------------------------- load into Neo4j
def run_cypher(cfg: Config, statement: str) -> str:
    cmd = shlex.split(cfg.cypher_shell) + ["--format", "plain", "--non-interactive"]
    if cfg.auth and cfg.auth != "none":
        user, _, pw = cfg.auth.partition("/")
        cmd += ["-u", user, "-p", pw]
    r = subprocess.run(cmd, input=statement, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"cypher-shell failed ({r.returncode}): {r.stderr.strip()[:2000]}")
    return r.stdout


def nodes_stmt(cfg, b):
    return (f"LOAD CSV WITH HEADERS FROM 'file:///nodes/b{b:03d}.tsv' AS row FIELDTERMINATOR '\\t'\n"
            f"CALL (row) {{ CREATE (:{cfg.label} {{sequence: row.sequence, length: toInteger(row.length)}}) }} "
            f"IN TRANSACTIONS OF 50000 ROWS;")


def edges_stmt(cfg, fname, idempotent):
    verb = "MERGE" if idempotent else "CREATE"   # MERGE only when re-running an interrupted file
    return (f"LOAD CSV WITH HEADERS FROM 'file:///edges/{fname}' AS row FIELDTERMINATOR '\\t'\n"
            f"CALL (row) {{ MATCH (p:Protein {{id: row.protein_id}}) MATCH (q:{cfg.label} {{sequence: row.peptide}}) "
            f"{verb} (p)-[:{cfg.rel_type}]->(q) }} IN TRANSACTIONS OF 20000 ROWS;")


def _started(cfg, stage, name):
    return cfg.state_dir / stage / f"{name}.start"


def _run_unit(cfg, stage, name, stmt):
    d = cfg.state_dir / stage
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.start").write_text(str(time.time()))
    t0 = time.time()
    run_cypher(cfg, stmt)
    _marker(cfg, stage, name, {"seconds": round(time.time() - t0, 1)})
    (d / f"{name}.start").unlink()
    return name, time.time() - t0


def load_nodes(cfg: Config, dry_run=False):
    load_plan(cfg)
    for b in range(cfg.buckets):
        name = f"b{b:03d}"
        if _is_done(cfg, "load_nodes", name):
            continue
        if _started(cfg, "load_nodes", name).exists():
            raise SystemExit(f"node file {name} was interrupted mid-load; nodes may be partially created "
                             f"and there is no index yet to MERGE on. Run 'reset-nodes' and start over.")
        if dry_run:
            print(nodes_stmt(cfg, b)); continue
        n, s = _run_unit(cfg, "load_nodes", name, nodes_stmt(cfg, b))
        print(f"nodes {n} loaded in {s:.0f}s", flush=True)


def reset_nodes(cfg: Config):
    run_cypher(cfg, f"MATCH (n:{cfg.label}) CALL (n) {{ DETACH DELETE n }} IN TRANSACTIONS OF 50000 ROWS;")
    for stage in ("load_nodes", "load_edges"):
        d = cfg.state_dir / stage
        if d.exists():
            for f in d.iterdir():
                f.unlink()
    print("all peptide nodes deleted and load markers cleared")


def create_index(cfg: Config, timeout_s=86400):
    """Unique constraint (= unique index) AFTER the bulk node load: the index is built in one pass
    and Neo4j fails it if any duplicate exists, which doubles as proof that dedup worked."""
    run_cypher(cfg, f"CREATE CONSTRAINT peptide_sequence IF NOT EXISTS FOR (p:{cfg.label}) "
                    f"REQUIRE p.sequence IS UNIQUE;")
    run_cypher(cfg, f"CREATE RANGE INDEX peptide_length IF NOT EXISTS FOR (p:{cfg.label}) ON (p.length);")
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        out = run_cypher(cfg, "SHOW INDEXES YIELD name, state, populationPercent "
                              "WHERE name IN ['peptide_sequence','peptide_length'] "
                              "RETURN name, state, populationPercent;")
        print(out.strip().replace("\n", " | "), flush=True)
        if "FAILED" in out:
            raise SystemExit("index population FAILED (duplicate sequences?) - see debug.log")
        if out.count("ONLINE") >= 2:
            _marker(cfg, "index", "peptide_sequence", {})
            return
        time.sleep(30)
    raise SystemExit("timeout waiting for indexes")


def load_edges(cfg: Config, parallel=1, dry_run=False):
    load_plan(cfg)
    if not _is_done(cfg, "index", "peptide_sequence"):
        raise SystemExit("run create-index first: without the Peptide.sequence index each edge would scan all peptides")
    units = []
    for b in range(cfg.buckets):
        for f in _read_marker(cfg, "group", f"b{b:03d}")["edge_files"]:
            name = f[:-4]
            if _is_done(cfg, "load_edges", name):
                continue
            idem = _started(cfg, "load_edges", name).exists()
            units.append((name, edges_stmt(cfg, f, idem)))
    print(f"load-edges: {len(units)} files to load, parallel={parallel}", flush=True)
    if dry_run:
        for _, s in units[:3]:
            print(s)
        return
    with ThreadPoolExecutor(parallel) as ex:
        futs = [ex.submit(_run_unit, cfg, "load_edges", n, s) for n, s in units]
        for f in as_completed(futs):
            n, s = f.result()
            print(f"edges {n} loaded in {s:.0f}s", flush=True)


def verify(cfg: Config):
    plan_ = load_plan(cfg)
    gr = [_read_marker(cfg, "group", f"b{b:03d}") for b in range(cfg.buckets)]
    exp_nodes, exp_edges = sum(s["distinct"] for s in gr), sum(s["pairs"] for s in gr)
    c = Neo4jHTTP(cfg.http_url, cfg.database, cfg.auth)
    got_nodes = c.query(f"MATCH (n:{cfg.label}) RETURN count(n)")[0][0]
    got_edges = c.query(f"MATCH ()-[r:{cfg.rel_type}]->() RETURN count(r)")[0][0]
    print(f"nodes: expected {exp_nodes:,} found {got_nodes:,} -> {'OK' if exp_nodes == got_nodes else 'MISMATCH'}")
    print(f"edges: expected {exp_edges:,} found {got_edges:,} -> {'OK' if exp_edges == got_edges else 'MISMATCH'}")
    dup = c.query(f"MATCH (n:{cfg.label}) WITH n.sequence AS s, count(*) AS c WHERE c > 1 RETURN count(s)")[0][0] \
        if got_nodes < 5_000_000 else "skipped (large graph; the unique constraint guarantees it)"
    print(f"duplicate peptide sequences: {dup}")
    sample = open(cfg.out_dir / "nodes" / "b000.tsv").readlines()[1].split("\t")[0]
    t0 = time.time()
    rows = c.query(f"MATCH (q:{cfg.label} {{sequence: $s}})<-[:{cfg.rel_type}]-(p:Protein) RETURN count(p)", {"s": sample})
    print(f"index lookup for '{sample}' -> {rows[0][0]} proteins in {(time.time() - t0) * 1000:.0f} ms")
