"""Configuration: defaults overridable through environment variables / CLI flags."""
import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Config:
    http_url: str = os.environ.get("NEO4J_HTTP_URL", "http://localhost:8054")
    database: str = os.environ.get("NEO4J_DATABASE", "neo4j")
    auth: str = os.environ.get("NEO4J_AUTH", "none")  # 'none' or user/password
    # command used to run Cypher for the load stages (statement is fed on stdin)
    cypher_shell: str = os.environ.get("CYPHER_SHELL_CMD", "docker exec -i kg_neo4j cypher-shell")
    work_dir: Path = field(default_factory=lambda: Path(os.environ.get("PIPELINE_WORK_DIR", ROOT / "work")))
    # digestion rules
    missed: int = 2
    min_len: int = 7
    max_len: int = 30
    # partitioning / batching
    buckets: int = 256            # hash partitions of the peptide space
    chunk_proteins: int = 250_000  # proteins per chunk (unit of work and of resume)
    page_size: int = 5_000         # proteins per HTTP page
    workers: int = 8
    edge_file_rows: int = 5_000_000
    # relationship / label names in the KG
    label: str = "Peptide"
    rel_type: str = "HAS_PEPTIDE"

    @property
    def plan_file(self): return self.work_dir / "plan.json"
    @property
    def parts_dir(self): return self.work_dir / "parts"
    @property
    def state_dir(self): return self.work_dir / "state"
    @property
    def out_dir(self): return self.work_dir / "out"   # mounted as Neo4j import dir
