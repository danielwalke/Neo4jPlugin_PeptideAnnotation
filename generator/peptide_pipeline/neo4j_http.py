"""Minimal Neo4j client on the HTTP Query API (stdlib only) - used for reads."""
import base64
import json
import time
import urllib.error
import urllib.request


class Neo4jHTTP:
    def __init__(self, base_url, database="neo4j", auth="none", timeout=900, retries=5):
        self.url = f"{base_url.rstrip('/')}/db/{database}/query/v2"
        self.timeout, self.retries = timeout, retries
        self.headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if auth and auth != "none":
            self.headers["Authorization"] = "Basic " + base64.b64encode(auth.encode()).decode()

    def query(self, statement, parameters=None):
        body = json.dumps({"statement": statement, "parameters": parameters or {}}).encode()
        for attempt in range(self.retries):
            try:
                req = urllib.request.Request(self.url, data=body, headers=self.headers)
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    return json.loads(r.read())["data"]["values"]
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if isinstance(e, urllib.error.HTTPError) and e.code < 500:
                    raise RuntimeError(f"{e}: {e.read()[:500]!r}") from e
                if attempt == self.retries - 1:
                    raise
                time.sleep(2 ** attempt)
