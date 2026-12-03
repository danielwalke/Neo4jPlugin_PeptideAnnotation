"""Ports of the self-test of the Java reference (MpaDigester) + local end-to-end test of the stages."""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from peptide_pipeline import stages  # noqa: E402
from peptide_pipeline.config import Config  # noqa: E402
from peptide_pipeline.digest import digest_tryptic as d, sanitized  # noqa: E402


class Digestion(unittest.TestCase):
    def test_proline_rule(self):
        self.assertEqual(d("AAKCCRPDDKEE", 2, 1, 50),
                         {"AAK", "CCRPDDK", "EE", "AAKCCRPDDK", "CCRPDDKEE", "AAKCCRPDDKEE"})

    def test_missed_cleavages(self):
        self.assertEqual(d("AAKCCRPDDKEE", 0, 1, 50), {"AAK", "CCRPDDK", "EE"})
        self.assertEqual(d("AAKCCRPDDKEE", 1, 1, 50), {"AAK", "CCRPDDK", "EE", "AAKCCRPDDK", "CCRPDDKEE"})

    def test_length_limits(self):
        self.assertEqual(d("AAKCCRPDDKEE", 2, 3, 7), {"AAK", "CCRPDDK"})

    def test_consecutive_sites_and_c_term_k(self):
        self.assertEqual(d("KKAK", 2, 1, 50), {"K", "AK", "KK", "KAK", "KKAK"})

    def test_more_missed_than_fragments(self):
        self.assertEqual(d("AAK", 2, 1, 50), {"AAK"})

    def test_nonstandard_letters(self):
        self.assertEqual(d("XBZUK*JR", 2, 1, 50), {"XBZUK", "*JR", "XBZUK*JR"})

    def test_case_sensitive(self):
        self.assertEqual(d("aakcc", 2, 1, 50), {"aakcc"})

    def test_no_met_clipping(self):
        self.assertEqual(d("MAEELLSSGKR", 2, 7, 30), {"MAEELLSSGK", "MAEELLSSGKR"})

    def test_dedup_within_protein(self):
        self.assertEqual(d("AAAKAAAK", 1, 1, 50), {"AAAK", "AAAKAAAK"})

    def test_kp_not_cleaved(self):
        self.assertEqual(d("PEPTIDEKPEPTIDEK", 1, 1, 50), {"PEPTIDEKPEPTIDEK"})

    def test_max_length(self):
        a30, a31 = "A" * 29 + "K", "G" * 30 + "K"
        self.assertEqual(d(a30 + a31, 0, 7, 30), {a30})

    def test_empty(self):
        self.assertEqual(d("", 2, 1, 50), set())

    def test_sanitized(self):
        self.assertEqual(sanitized(15, 0, 0), (10, 7, 50))
        self.assertEqual(sanitized(-1, 9, 5), (0, 9, 9))


PROTEINS = [("UniProtKB:P1", "AAAAAAAKCCCCCCCK"), ("UniProtKB:P2", "GGGGGGGKCCCCCCCK"),   # share CCCCCCCK
            ("UniProtKB:P3", "CCCCCCCKCCCCCCCK"), ("UniProtKB:P4", ""), ("UniProtKB:P5", "AAAAAAAKAAAAAAAK")]


class FakeClient:
    def __init__(self, *a, **k): pass

    def query(self, stmt, params=None):
        rows = sorted((i, s) for i, s in PROTEINS if s)
        if stmt.startswith("MATCH (p:Protein) WHERE p.id > $lo RETURN"):   # plan query
            k = [i for i, _ in sorted(PROTEINS) if i > params["lo"]]
            return [[k[params["n"]]]] if params["n"] < len(k) else []
        rows = [[i, s] for i, s in rows if params["lo"] < i <= params["hi"]]
        return rows[:params["n"]]


class EndToEnd(unittest.TestCase):
    def test_cross_protein_dedup(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            cfg = Config(work_dir=tmp, buckets=3, chunk_proteins=2, page_size=2, workers=1, min_len=7, max_len=30)
            with mock.patch.object(stages, "Neo4jHTTP", FakeClient), \
                 mock.patch("peptide_pipeline.stages._client", lambda p: FakeClient()):
                stages.plan(cfg)
                chunks = json.loads(cfg.plan_file.read_text())["chunks"]
                self.assertGreaterEqual(len(chunks), 2)
                with mock.patch("peptide_pipeline.stages.ProcessPoolExecutor", _Inline):
                    stages.digest(cfg)
                    stages.group(cfg)
            nodes = set()
            for f in (tmp / "out" / "nodes").glob("b*.tsv"):
                nodes |= {l.split("\t")[0] for l in f.read_text().splitlines()[1:]}
            edges = []
            for f in (tmp / "out" / "edges").glob("*.tsv"):
                edges += [tuple(l.split("\t")) for l in f.read_text().splitlines()[1:]]
            self.assertEqual(len(edges), len(set(edges)))            # no duplicate edges
            self.assertEqual(len(nodes), len({e[0] for e in edges}))  # one node per distinct peptide
            by_pep = {}
            for pep, prot in edges:
                by_pep.setdefault(pep, set()).add(prot)
            self.assertEqual(by_pep["CCCCCCCK"], {"UniProtKB:P1", "UniProtKB:P2", "UniProtKB:P3"})
        finally:
            shutil.rmtree(tmp)


class _Inline:
    def __init__(self, *a, **k): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def map(self, fn, it): return map(fn, it)


if __name__ == "__main__":
    unittest.main()
