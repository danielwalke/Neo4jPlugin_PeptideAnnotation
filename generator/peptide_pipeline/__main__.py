import argparse

from . import stages
from .config import Config


def main():
    cfg = Config()
    ap = argparse.ArgumentParser(prog="peptide_pipeline", description=__doc__)
    ap.add_argument("--work-dir"); ap.add_argument("--workers", type=int)
    ap.add_argument("--buckets", type=int); ap.add_argument("--chunk-proteins", type=int)
    ap.add_argument("--page-size", type=int)
    ap.add_argument("--missed", type=int); ap.add_argument("--min-len", type=int); ap.add_argument("--max-len", type=int)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan", help="split the protein id space into chunks")
    p.add_argument("--max-proteins", type=int, default=0, help="only plan the first N proteins (sample run)")
    for c in ("digest", "group", "stats", "load-nodes", "reset-nodes", "create-index", "verify"):
        q = sub.add_parser(c)
        if c == "load-nodes":
            q.add_argument("--dry-run", action="store_true")
    q = sub.add_parser("load-edges")
    q.add_argument("--parallel", type=int, default=1); q.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    from pathlib import Path
    if a.work_dir: cfg.work_dir = Path(a.work_dir).resolve()
    for k in ("workers", "buckets", "chunk_proteins", "page_size", "missed", "min_len", "max_len"):
        if getattr(a, k) is not None: setattr(cfg, k, getattr(a, k))
    cmd = a.cmd
    if cmd == "plan": stages.plan(cfg, a.max_proteins)
    elif cmd == "digest": stages.digest(cfg)
    elif cmd == "group": stages.group(cfg)
    elif cmd == "stats": stages.stats(cfg)
    elif cmd == "load-nodes": stages.load_nodes(cfg, a.dry_run)
    elif cmd == "reset-nodes": stages.reset_nodes(cfg)
    elif cmd == "create-index": stages.create_index(cfg)
    elif cmd == "load-edges": stages.load_edges(cfg, a.parallel, a.dry_run)
    elif cmd == "verify": stages.verify(cfg)


if __name__ == "__main__":
    main()
