"""Synthetic GH fixtures only. No credentials, push or dispatch."""

import copy
import hashlib
import json
from pathlib import Path
import unittest

import hermes_delivery as h
import release


class WorkflowTest(unittest.TestCase):
    def test_candidate_switch_is_independent_of_tag_delivery(self):
        workflows = Path(__file__).resolve().parents[2] / ".github" / "workflows"
        build = (workflows / "kapsule-staging.yml").read_text()
        publish = (workflows / "tagged-release.yml").read_text()
        condition = build.split("  candidate:", 1)[1].split("runs-on:", 1)[0]
        self.assertIn("github.event_name == 'push' && github.ref == 'refs/heads/main'", condition)
        self.assertIn("vars.CONVERSATIONS_CANDIDATE_ENABLED == 'true'", condition)
        self.assertNotIn("CONVERSATIONS_PRE_TAG_ENABLED", build)
        self.assertNotIn("CONVERSATIONS_CANDIDATE_ENABLED", publish)
        self.assertNotIn("vars.CONVERSATIONS_PRE_TAG_ENABLED", publish)
        for target in ("STAGING", "PRODUCTION"):
            variable = f"CONVERSATIONS_{target}_PRE_TAG_ENABLED"
            self.assertNotIn(variable, build)
            env = "CONVERSATIONS_PRE_TAG_ENABLED" if target == "STAGING" else variable
            self.assertEqual(publish.count(env + ": ${{ vars." + variable + " }}"), 1)


class BindingTest(unittest.TestCase):
    def setUp(self):
        self.sha = "a" * 40
        self.rc = "v1.2.3-rc.2"
        self.base = dict(
            source_sha=self.sha,
            target="staging",
            repository=h.REPOSITORY,
            marker="b" * 64,
            definition_sha=self.sha,
            tag=self.rc,
            run_id=7,
            attempt=2,
            artifact_id=19,
            digests={"backend": "sha256:" + "c" * 64, "frontend": "sha256:" + "d" * 64},
        )
        self.candidate = dict(
            repository=h.REPOSITORY,
            source_sha=self.sha,
            definition_sha=self.sha,
            target="staging",
            run_id=7,
            run_attempt=2,
        )
        for name in h.IMAGES:
            self.candidate[name] = dict(
                repository=h.REGISTRY + "/conversations-" + name, digest=self.base["digests"][name]
            )
        self.manifest = dict(self.candidate, tag=self.rc)
        self.prod = dict(
            self.base,
            tag="v1.2.3",
            target="production",
            rc_tag=self.rc,
            manifest_sha256=hashlib.sha256(release.serialized(self.manifest)).hexdigest(),
        )
        for key in ["run_id", "attempt", "artifact_id"]:
            del self.prod[key]

    def select(self, scope, prod=False):
        return h.selection(
            h.PREFIX + json.dumps(scope), "v1.2.3" if prod else self.rc, self.sha, prod, self.sha
        )

    def resolve(self, scope, valid=True):
        return h.resolve(
            scope,
            lambda s: self.candidate,
            lambda tag: {"tag_name": tag},
            lambda record: self.manifest,
            lambda record, candidate: valid,
            release.serialized,
        )

    def test_exact(self):
        self.assertEqual(self.resolve(self.select(self.base)), self.candidate)
        self.assertEqual(self.resolve(self.select(self.prod, True)), self.manifest)

    def test_wrong_identity(self):
        for key, value in dict(
            target="production",
            source_sha="f" * 40,
            tag="v1.2.3",
            run_id=True,
            attempt=0,
            artifact_id=-1,
            marker="invalid",
            definition_sha="c" * 40,
            repository="fork",
        ).items():
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.select({**self.base, key: value})
        with self.assertRaises(ValueError):
            self.select(dict(self.prod, rc_tag="v1.2.4-rc.1"), True)
        with self.assertRaises(ValueError):
            h.selection(h.PREFIX + '{"tag":"a","tag":"b"}', self.rc, self.sha, False, self.sha)

    def test_refuse_substitution_or_revocation(self):
        for name in h.IMAGES:
            for scope in (self.base, self.prod):
                other = copy.deepcopy(scope)
                other["digests"][name] = "sha256:" + "f" * 64
                with self.assertRaises(ValueError):
                    self.resolve(other)
        with self.assertRaises(ValueError):
            self.resolve(self.prod, False)
        self.manifest["deployment_id"] = 88
        with self.assertRaises(ValueError):
            self.resolve(self.prod)

    def test_retry(self):
        saved = dict(self.manifest, hermes=self.base)
        h.check_saved(saved, self.base)
        with self.assertRaises(ValueError):
            h.check_saved(saved, dict(self.base, attempt=3))
        with self.assertRaises(ValueError):
            h.check_saved(saved, None)

    def test_non_hermes_and_malformed(self):
        commit = dict(type="commit", sha=self.sha)
        self.assertIsNone(h.annotation_for(lambda p: dict(object=commit), self.rc, self.sha))

        def get(path):
            if path.startswith("git/ref/"):
                return dict(object=dict(type="tag", sha="f" * 40))
            return dict(tag=self.rc, object=commit, message="hermes-conversations-bad")

        with self.assertRaises(ValueError):
            h.annotation_for(get, self.rc, self.sha)


if __name__ == "__main__":
    unittest.main()
