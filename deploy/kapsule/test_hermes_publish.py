"""Integration with the existing publication coordinator, all external effects mocked."""

import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import patch

import hermes_delivery as bridge
import release
from test_release import manifest, SERVER, SHA


class Publish(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        temp = stack.enter_context(tempfile.TemporaryDirectory())
        stack.callback(os.chdir, os.getcwd())
        os.chdir(temp)
        for target in ("staging", "production"):
            path = Path(f"source/deploy/kapsule/{target}.yaml")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("fixture")
        self.proof = manifest()
        self.proof["frontend"]["digest"] = "sha256:" + "e" * 64
        self.digests = {n: self.proof[n]["digest"] for n in bridge.IMAGES}
        self.scope = dict(
            repository=bridge.REPOSITORY,
            source_sha=SHA,
            definition_sha=SHA,
            tag=self.proof["tag"],
            target="staging",
            marker="1" * 64,
            digests=self.digests,
            run_id=42,
            attempt=2,
            artifact_id=3,
        )
        stack.enter_context(
            patch.dict(
                os.environ,
                RELEASE_TAG=self.scope["tag"],
                SOURCE_SHA=SHA,
                GITHUB_SHA=SHA,
                RELEASE_VALIDATORS="fixture",
                RELEASE_CLUSTER_SERVER=SERVER,
                RELEASE_REGISTRY=bridge.REGISTRY,
                TARGET_REGISTRY_CONFIG="target.json",
                SOURCE_REGISTRY_CONFIG="source.json",
                CONVERSATIONS_PRE_TAG_ENABLED="true",
                DELIVERY_KEY="release",
            )
        )
        self.commands = []

        def execute(*args, **kw):
            self.commands.append(args)
            if args[0] == "git":
                return SHA
            if args[:2] == ("oras", "resolve"):
                return self.digests["frontend" if "frontend" in args[-1] else "backend"]
            return ""

        def package(args, env, check):
            (Path(env["BUNDLE_OUTPUT_DIR"]) / "conversations-0.74.0.tgz").write_bytes(
                b"fixture"
            )

        def api(path, *args, **kwargs):
            if path.startswith("git/ref/"):
                return dict(object=dict(type="tag", sha="f" * 40))
            if path.startswith("git/tags/"):
                return dict(
                    tag=self.scope["tag"],
                    message=bridge.PREFIX + json.dumps(self.scope),
                    object=dict(type="commit", sha=SHA),
                )
            return {"id": 7}

        self.effects = {}
        for name, value in dict(
            resolve_tag=SHA,
            active_deployment=None,
            registry_tags=["0.73.1"],
            release_for={"id": 1},
            download=None,
            upload=None,
            existing_digest=None,
            wait_for_receipt=None,
            read_manifest=self.proof,
            receipt=True,
        ).items():
            self.effects[name] = stack.enter_context(
                patch.object(release, name, return_value=value)
            )
        stack.enter_context(patch.object(release, "api", side_effect=api))
        stack.enter_context(patch.object(release, "command", side_effect=execute))
        stack.enter_context(
            patch.object(release.subprocess, "run", side_effect=package)
        )
        self.reader = stack.enter_context(
            patch.object(
                bridge,
                "load_candidate",
                return_value=bridge.manifest_for(SHA, 42, 2, self.digests),
            )
        )

    def production(self):
        self.scope.update(
            target="production",
            tag="v0.1.0",
            rc_tag=self.proof["tag"],
            manifest_sha256=hashlib.sha256(release.serialized(self.proof)).hexdigest(),
        )
        for key in ["attempt", "run_id", "artifact_id"]:
            del self.scope[key]
        os.environ.update(
            CONVERSATIONS_PRODUCTION_PRE_TAG_ENABLED="true",
            RELEASE_TAG=self.scope["tag"],
            RELEASE_REGISTRY="rg.fr-par.scw.cloud/assistant-rh-production",
        )

    def verify(self, config):
        release.publish()
        self.assertFalse(any(c[0] == "docker" for c in self.commands))
        copies = [c for c in self.commands if c[:2] == ("oras", "cp")]
        self.assertEqual(len(copies), 2)
        for name in bridge.IMAGES:
            self.assertTrue(
                any(
                    c[3] == config
                    and c[-2]
                    == bridge.REGISTRY
                    + "/conversations-"
                    + name
                    + "@"
                    + self.digests[name]
                    for c in copies
                )
            )
        saved = json.loads(
            next(
                c.args[2]
                for c in self.effects["upload"].call_args_list
                if c.args[1] == "delivery.json"
            )
        )
        self.assertEqual(saved["hermes"], self.scope)
        self.effects["wait_for_receipt"].assert_called_once()

    def test_stage(self):
        self.verify("target.json")
        self.reader.assert_called_once_with(self.scope)

    def test_promote(self):
        self.production()
        self.verify("source.json")
        self.reader.assert_not_called()
        self.effects["receipt"].assert_called_once()

    def saved(self, name):
        return json.loads(
            next(
                c.args[2]
                for c in self.effects["upload"].call_args_list
                if c.args[1] == name
            )
        )

    def recover(self):
        release.publish()
        original = self.saved("delivery.json")
        self.effects["read_manifest"].return_value = original
        self.effects["upload"].reset_mock()
        self.effects["receipt"].reset_mock()
        self.reader.reset_mock()
        self.commands.clear()
        os.environ.update(DELIVERY_KEY="123", GITHUB_SHA="9" * 40)
        return original

    def test_redeploy_staging_and_resume(self):
        self.recover()
        release.publish()
        recovered = self.saved("redelivery-123-delivery.json")
        self.assertEqual(recovered["hermes"], self.scope)
        self.assertEqual(recovered["definition_sha"], "9" * 40)
        self.reader.assert_not_called()
        self.effects["download"].return_value = release.serialized(recovered)
        original = self.effects["read_manifest"].return_value
        self.effects["read_manifest"].side_effect = [original, recovered]
        self.effects["upload"].reset_mock()
        with patch.object(release, "complete") as done:
            release.publish()
            done.assert_called_once_with(recovered)
        self.effects["upload"].assert_not_called()

    def test_redeploy_production(self):
        self.production()
        self.recover()
        release.publish()
        self.assertEqual(
            self.saved("redelivery-123-delivery.json")["hermes"], self.scope
        )
        self.assertEqual(len([c for c in self.commands if c[:2] == ("oras", "cp")]), 2)
        self.reader.assert_not_called()

    def test_redeploy_refuses_drift_and_revocation(self):
        original = self.recover()
        for change in [
            {"hermes": None},
            {"hermes": dict(self.scope, marker="5" * 64)},
            {"backend": dict(original["backend"], digest="sha256:" + "6" * 64)},
            {"definition_sha": "f" * 40},
            {"cluster_server": "https://other.invalid:6443"},
        ]:
            self.effects["read_manifest"].return_value = {**original, **change}
            with self.assertRaises((ValueError, RuntimeError)):
                release.publish()
        self.effects["read_manifest"].return_value = original
        self.effects["receipt"].return_value = None
        with self.assertRaises(RuntimeError):
            release.publish()
        self.effects["upload"].assert_not_called()
        self.assertFalse(any(c[0] == "oras" for c in self.commands))

    def test_disabled_or_changed(self):
        for env in [
            dict(CONVERSATIONS_PRE_TAG_ENABLED="false"),
            dict(GITHUB_SHA="0" * 40),
        ]:
            with (
                patch.dict(os.environ, env),
                self.assertRaises((ValueError, RuntimeError)),
            ):
                release.publish()
        self.effects["upload"].assert_not_called()
        self.assertFalse(any(c[0] == "oras" for c in self.commands))

    def test_staging_flag_never_enables_production(self):
        self.production()
        del os.environ["CONVERSATIONS_PRODUCTION_PRE_TAG_ENABLED"]
        with self.assertRaisesRegex(RuntimeError, "disabled"):
            release.publish()
        self.effects["upload"].assert_not_called()

    def test_revocation(self):
        self.production()
        self.effects["receipt"].return_value = None
        with self.assertRaises(ValueError):
            release.publish()
        self.effects["upload"].assert_not_called()
        self.assertFalse(any(c[0] == "oras" for c in self.commands))


if __name__ == "__main__":
    unittest.main()
