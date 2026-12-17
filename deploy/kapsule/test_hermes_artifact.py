import copy
import hashlib
import io
import json
import os
import unittest
import zipfile
from unittest.mock import patch

import hermes_delivery as h


class Candidate(unittest.TestCase):
    def setUp(self):
        self.scope = dict(
            run_id=123,
            attempt=2,
            artifact_id=41,
            source_sha="a" * 40,
            digests=dict(backend="sha256:" + "b" * 64, frontend="sha256:" + "c" * 64),
        )
        self.raw = h.manifest_for("a" * 40, 123, 2, self.scope["digests"])
        self.workflow = dict(path=".github/workflows/kapsule-staging.yml", id=4)
        repo = dict(full_name=h.REPOSITORY, id=17)
        self.run = dict(
            id=123,
            run_attempt=2,
            head_sha="a" * 40,
            head_branch="main",
            event="push",
            workflow_id=4,
            path=self.workflow["path"],
            status="completed",
            conclusion="success",
            repository=repo,
            head_repository=repo,
        )
        self.attempt = copy.deepcopy(self.run)
        self.item = dict(
            name="conversations-staging-candidate-2",
            id=41,
            expired=False,
            expires_at="2099-12-17T00:00:00Z",
            workflow_run=dict(
                id=123,
                head_sha="a" * 40,
                head_branch="main",
                repository_id=17,
                head_repository_id=17,
            ),
        )
        self.pack()

    def pack(self, name="candidate.json"):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr(name, json.dumps(self.raw))
        self.archive = data.getvalue()
        self.item["digest"] = "sha256:" + hashlib.sha256(self.archive).hexdigest()

    def open(self, request, timeout):
        self.assertEqual(request.get_header("Authorization"), "Bearer fixture")
        path = request.full_url.removeprefix(
            "https://api.github.com/repos/DGAFP/conversations/actions/"
        )
        routes = {
            "workflows/kapsule-staging.yml": self.workflow,
            "runs/123": self.run,
            "runs/123/attempts/2": self.attempt,
            "runs/123/artifacts?name=conversations-staging-candidate-2&per_page=2": dict(
                total_count=1, artifacts=[self.item]
            ),
        }
        data = io.BytesIO(
            self.archive if path == "artifacts/41/zip" else json.dumps(routes[path]).encode()
        )
        data.url = request.full_url
        return data

    def load(self):
        with (
            patch.dict(os.environ, GH_TOKEN="fixture"),
            patch("urllib.request.build_opener", return_value=self),
        ):
            return h.load_candidate(self.scope)

    def test_exact(self):
        self.assertEqual(self.load(), self.raw)

    def test_stale_or_fork(self):
        for obj, key, value in [
            (self.run, "head_branch", "staging"),
            (self.run, "conclusion", "failure"),
            (self.attempt, "run_attempt", 1),
            (self.attempt["head_repository"], "id", 87),
            (self.item, "expired", True),
            (self.item, "expires_at", "2000-01-01T00:00:00Z"),
            (self.item, "digest", "sha256:" + "0" * 64),
            (self.item, "id", 29),
        ]:
            with (
                self.subTest(key=key),
                patch.dict(obj, {key: value}),
                self.assertRaises(ValueError),
            ):
                self.load()

    def test_archive_shape_and_bytes(self):
        self.pack("../candidate.json")
        with self.assertRaises(ValueError):
            self.load()
        self.raw["backend"]["digest"] = "sha256:" + "e" * 64
        self.pack()
        with self.assertRaises(ValueError):
            self.load()


if __name__ == "__main__":
    unittest.main()
