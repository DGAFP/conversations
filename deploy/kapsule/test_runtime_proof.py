"""Simulated Kubernetes reads and GitHub release assets, including negative cases."""
import copy
import os
import unittest
from unittest.mock import patch

import release
import runtime_proof as rt

SHA = "a" * 40
D = "sha256:" + "b" * 64


class Runtime(unittest.TestCase):
    def setUp(self):
        self.m = dict(schema=1, tag="v1.2.3", target="production", source_sha=SHA,
                      registry=rt.REGISTRY, chart_digest=D, chart_version="1.0.0",
                      delivery_key="release", supersedes_deployment_id=None,
                      candidate="v1.2.3-rc.1", deployment_id=7)
        for k in rt.PARTS:
            self.m[k] = dict(repository=rt.REGISTRY + "/conversations-" + k, digest=D)
        self.rc = copy.deepcopy(self.m)
        self.rc.update(tag=self.m["candidate"], target="staging")
        self.receipt = dict(manifest_sha256=rt.canonical_sha256(self.rc), validated=True,
                            target="staging", source_sha=SHA, tag=self.rc["tag"])
        self.resources = {}
        meta = dict(generation=1)
        flags = [dict(type=k, status="True") for k in ("Ready", "Released", "TestSuccess")]
        self.resources["conversations-delivery"] = dict(
            metadata=meta, spec=dict(url="oci://" + rt.REGISTRY + "/conversations"),
            status=dict(observedGeneration=1, conditions=flags, artifact=dict(revision="1.0.0@" + D)))
        history = dict(appVersion=SHA, chartVersion="1.0.0+build",
                       testHooks=dict(test=dict(phase="Succeeded")))
        self.resources["conversations"] = dict(
            metadata=meta, spec=dict(test=dict(enable=True)),
            status=dict(observedGeneration=1, conditions=flags, history=[history],
                        lastAttemptedRevisionDigest=D))
        self.pods, self.slices = [], {}
        for part in rt.WORKERS:
            name = "conversations-" + part
            image = rt.identity(self.m)["images"][part.split("-")[0]]
            self.resources[name] = dict(
                metadata=meta,
                spec=dict(template=dict(spec=dict(containers=[dict(image=image, name="conversations")]))),
                status=dict(observedGeneration=1, updatedReplicas=1, readyReplicas=1,
                            availableReplicas=1, replicas=1))
            if part in rt.PARTS:
                ref = dict(namespace="conversations", kind="Pod", uid=part, name=name)
                endpoint = dict(targetRef=ref, addresses=["192.0.2.1"], conditions=dict(ready=True))
                labels = {"kubernetes.io/service-name": name}
                self.slices[name] = dict(items=[dict(metadata=dict(labels=labels), endpoints=[endpoint])])
                container = dict(name="conversations", ready=True, state=dict(running={}), imageID=image)
                status = dict(phase="Running", conditions=flags, containerStatuses=[container],
                              podIPs=[dict(ip="192.0.2.1")])
                self.pods.append(dict(metadata=dict(uid=part, name=name), status=status))
        self.proof = dict(self.observe(), rc_manifest_sha256=rt.canonical_sha256(self.rc),
                          rc_receipt_sha256=rt.canonical_sha256(self.receipt), validated=True, validator="pcasad")

    def get(self, kind, name):
        if kind == "pods":
            return dict(items=self.pods)
        if kind == "endpointslices":
            return self.slices[name]
        return self.resources[name]

    def observe(self):
        return rt.observe(self.m, self.get, rt.canonical_sha256({}))

    def test_exact_images(self):
        self.assertTrue(rt.validate(self.proof, self.m, self.rc, self.receipt))
        self.pods[0]["status"]["containerStatuses"][0]["imageID"] = "other"
        with self.assertRaises(ValueError):
            self.observe()

    def test_runtime_changes(self):
        for target, key, wrong in [
            (self.resources["conversations"]["spec"], "values", {"changed": True}),
            (self.resources["conversations"]["status"]["history"][0], "testHooks", {}),
            (self.resources["conversations-backend-celery-default"]["status"], "readyReplicas", 0),
            (self.slices["conversations-frontend"], "items", []),
            (self.pods[1]["metadata"], "deletionTimestamp", "now"),
            (self.pods[0]["status"], "podIPs", []),
            (self.m, "target", "staging"),
        ]:
            with self.subTest(key=key), patch.dict(target, {key: wrong}), self.assertRaises(ValueError):
                self.observe()

    def test_bad_receipt(self):
        for key in ("rc_receipt_sha256", "manifest_sha256", "images", "tag", "deployment_id"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                rt.validate(dict(self.proof, **{key: "other"}), self.m, self.rc, self.receipt)

    def test_github_rechecks_rc_and_both_revocations(self):
        assets = {"prod": {rt.ASSET: self.proof}, "rc": {"receipt.json": self.receipt}}
        actor = dict(type="User", login="pcasad")

        def asset(record, name):
            return dict(uploader=actor) if name in assets[record] else None

        def download(record, name):
            return release.serialized(assets[record][name])

        with (
            patch.dict(os.environ, RELEASE_VALIDATORS="pcasad"),
            patch.object(release, "asset", side_effect=asset),
            patch.object(release, "download", side_effect=download),
            patch.object(release, "resolve_tag", return_value=SHA),
            patch.object(release, "release_for", return_value="rc"),
            patch.object(release, "read_manifest", return_value=self.rc),
        ):
            self.assertEqual(release.receipt("prod", self.m), self.proof)
            for record in assets:
                with patch.dict(assets[record], {"revocation.json": {}}):
                    self.assertIsNone(release.receipt("prod", self.m))
            actor["type"] = "Bot"
            self.assertIsNone(release.receipt("prod", self.m))


if __name__ == "__main__":
    unittest.main()
