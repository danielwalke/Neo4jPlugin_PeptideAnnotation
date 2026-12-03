"""Offline end-to-end test of scripts/build_from_kg.sh (no Neo4j needed).

A tiny HTTP server mimics the two Query-API requests the generator makes (`plan` and the page query)
over synthetic proteins. The real pipeline (plan -> digest -> build_index --input parts -> verify) runs
against it, and the resulting SQLite shards are compared with an independently computed expected set.

Run:  python3 -m unittest discover -s tests -v      (stdlib only; needs `sort` and `curl`)
"""
import json, os, random, sqlite3, subprocess, sys, tempfile, threading, unittest, zlib
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "generator"))
from peptide_pipeline.digest import digest_tryptic  # noqa: E402

AA = "ACDEFGHIKLMNPQRSTVWY"


def make_proteins(n=600, seed=3):
    rnd = random.Random(seed)
    prots = {}
    shared = "".join(rnd.choice("ACDEFGHVSTLIM") for _ in range(12)) + "K"      # peptide shared by many proteins
    for i in range(n):
        body = "".join(rnd.choice(AA) for _ in range(rnd.randint(60, 400)))
        if i % 7 == 0:
            body = shared + body
        if i % 11 == 0:                       # same peptide in its I- and L-spelling inside ONE protein
            body += "AAAAGILGGVR" + "AAAAGLLGGVR"
        prots[f"UniProtKB:Q{i:06d}"] = body
    prots["UniProtKB:Q999999"] = ""            # protein without sequence must be skipped
    return prots


class Handler(BaseHTTPRequestHandler):
    prots = {}

    def log_message(self, *a): pass

    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        st, p = req["statement"], req.get("parameters", {})
        ids = sorted(self.prots)
        if "SKIP $n" in st:                                            # plan
            ids = [i for i in ids if i > p["lo"]]
            vals = [[ids[p["n"]]]] if len(ids) > p["n"] else []
        else:                                                          # page query (sequence IS NOT NULL)
            vals = [[i, self.prots[i]] for i in ids if p["lo"] < i <= p["hi"] and self.prots[i]][: p["n"]]
        body = json.dumps({"data": {"fields": [], "values": vals}}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(body)


class OfflinePipelineTest(unittest.TestCase):
    def test_kg_to_index(self):
        Handler.prots = make_proteins()
        srv = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, NEO4J_HTTP_URL=f"http://127.0.0.1:{srv.server_port}", WORK_DIR=f"{td}/work",
                       INDEX_DIR=f"{td}/idx", TMP_DIR=f"{td}/tmp", WORKERS="2", CHUNK_PROTEINS="100", KEEP_PARTS="1")
            r = subprocess.run([os.path.join(ROOT, "scripts", "build_from_kg.sh")], env=env, capture_output=True, text=True)
            srv.shutdown(); srv.server_close()
            self.assertEqual(r.returncode, 0, r.stdout[-2000:] + r.stderr[-2000:])
            self.assertIn("0 missing", r.stdout)

            expected = set()
            for pid, seq in Handler.prots.items():
                for pep in digest_tryptic(seq, 2, 7, 30) if seq else ():
                    expected.add((pep.replace("I", "L"), pid.removeprefix("UniProtKB:")))
            got = set()
            for s in range(256):
                con = sqlite3.connect(f"file:{td}/idx/pep_{s:03d}.sqlite?mode=ro", uri=True)
                for seq, acc in con.execute("SELECT seq, acc FROM pep"):
                    self.assertEqual(zlib.crc32(seq.encode()) % 256, s, "row in wrong shard")
                    self.assertNotIn("I", seq, "index key must be I->L normalised")
                    got.add((seq, acc))
                con.close()
            self.assertEqual(got, expected)
            raw = sum(len(digest_tryptic(q, 2, 7, 30)) for q in Handler.prots.values() if q)
            self.assertLess(len(got), raw, "the I/L spellings inside one protein must collapse")


if __name__ == "__main__":
    unittest.main()
