"""Conversations production observations. No network, credentials or writes here."""
import hashlib
import json
import re

KIND = "conversations.production.runtime.v1"
ASSET = "production-runtime.json"
REGISTRY = "rg.fr-par.scw.cloud/assistant-rh-production"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
SHA = re.compile(r"[0-9a-f]{40}")
HASH = re.compile(r"[0-9a-f]{64}")
PARTS = ("backend", "frontend")
WORKERS = ("backend", "frontend", "backend-celery-default")


def require(ok):
    if not ok:
        raise ValueError("Invalid production delivery evidence")


def canonical_sha256(data):
    raw = (json.dumps(data, sort_keys=True, indent=2) + "\n").encode()
    return hashlib.sha256(raw).hexdigest()


def identity(manifest):
    tag = manifest["tag"]
    require(manifest["schema"] == 1 and manifest["target"] == "production"
            and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag)
            and manifest["registry"] == REGISTRY and SHA.fullmatch(manifest["source_sha"])
            and DIGEST.fullmatch(manifest["chart_digest"])
            and type(manifest["deployment_id"]) is int and manifest["deployment_id"] > 0
            and manifest["delivery_key"] == "release" and not manifest["supersedes_deployment_id"]
            and re.fullmatch(re.escape(tag) + r"-rc\.[1-9][0-9]*", manifest["candidate"]))
    images = {}
    for part in PARTS:
        item = manifest[part]
        require(item["repository"] == REGISTRY + "/conversations-" + part
                and DIGEST.fullmatch(item["digest"]))
        images[part] = item["repository"] + "@" + item["digest"]
    return dict(kind=KIND, manifest_sha256=canonical_sha256(manifest), tag=tag, target="production",
                deployment_id=manifest["deployment_id"], source_sha=manifest["source_sha"],
                rc_tag=manifest["candidate"], images=images,
                flux_revision=manifest["chart_version"] + "@" + manifest["chart_digest"])


def validate(proof, manifest, rc, receipt):
    expected = identity(manifest)
    require(all(proof.get(key) == value for key, value in expected.items()))
    require(rc["target"] == "staging" and rc["source_sha"] == manifest["source_sha"]
            and rc["tag"] == manifest["candidate"] and rc["delivery_key"] == "release"
            and all(rc[k]["digest"] == manifest[k]["digest"] for k in PARTS)
            and receipt["validated"] is True and receipt["target"] == "staging"
            and receipt["tag"] == rc["tag"] and receipt["source_sha"] == rc["source_sha"]
            and receipt["manifest_sha256"] == canonical_sha256(rc) == proof["rc_manifest_sha256"]
            and proof["rc_receipt_sha256"] == canonical_sha256(receipt))
    if manifest.get("hermes"):
        scope = manifest["hermes"]
        require(scope["manifest_sha256"] == canonical_sha256(rc) and scope["rc_tag"] == rc["tag"]
                and scope["digests"] == {p: rc[p]["digest"] for p in PARTS})
    require(proof["validator"] == "pcasad" and proof["validated"] is True
            and HASH.fullmatch(proof["helm_values_sha256"])
            and set(proof["replicas"]) == set(WORKERS)
            and all(type(n) is int and n > 0 for n in proof["replicas"].values())
            and proof["ready_endpoints"] == {k: proof["replicas"][k] for k in PARTS})
    return proof


def ready(obj, required):
    status = obj["status"]
    require(status["observedGeneration"] == obj["metadata"]["generation"])
    flags = {c["type"]: c["status"] for c in status["conditions"]}
    require(all(flags.get(k) == "True" for k in required) and flags.get("Reconciling") != "True"
            and flags.get("Stalled") != "True")


def check_endpoints(service, slices, pods, image, desired):
    by_uid = {p["metadata"]["uid"]: p for p in pods}
    serving = set()
    for item in slices:
        require(item["metadata"]["labels"]["kubernetes.io/service-name"] == service)
        for endpoint in item["endpoints"]:
            cond = endpoint["conditions"]
            ref = endpoint["targetRef"]
            require(cond["ready"] is True and cond.get("serving", True) is True
                    and cond.get("terminating", False) is False
                    and ref["kind"] == "Pod" and ref["namespace"] == "conversations")
            pod = by_uid[ref["uid"]]
            meta, status = pod["metadata"], pod["status"]
            require(meta["name"] == ref["name"] and not meta.get("deletionTimestamp")
                    and status["phase"] == "Running"
                    and any(x["type"] == "Ready" and x["status"] == "True" for x in status["conditions"])
                    and set(endpoint["addresses"]) <= {x["ip"] for x in status["podIPs"]}
                    and endpoint["addresses"])
            container, = [x for x in status["containerStatuses"] if x["name"] == "conversations"]
            require(container["ready"] is True and "running" in container["state"]
                    and container["imageID"].removeprefix("docker-pullable://") == image)
            serving.add(ref["uid"])
    require(len(serving) == desired)
    return len(serving)


def observe(manifest, get, helm_hash):
    """Read only fixed objects in the production Conversations namespace."""
    info = identity(manifest)
    source = get("ocirepository", "conversations-delivery")
    helm = get("helmrelease", "conversations")
    ready(source, ["Ready"])
    ready(helm, ["Ready", "Released", "TestSuccess"])
    history = helm["status"]["history"][0]
    hooks = history["testHooks"]
    require(source["spec"]["url"] == "oci://" + REGISTRY + "/conversations"
            and source["status"]["artifact"]["revision"] == info["flux_revision"]
            and helm["status"]["lastAttemptedRevisionDigest"] == manifest["chart_digest"]
            and helm["spec"]["test"]["enable"] is True
            and not helm["spec"]["test"].get("ignoreFailures", False)
            and history["appVersion"] == manifest["source_sha"]
            and history["chartVersion"].startswith(manifest["chart_version"] + "+")
            and hooks and all(x["phase"] == "Succeeded" for x in hooks.values())
            and canonical_sha256(helm["spec"].get("values", {})) == helm_hash)
    counts, serving = {}, {}
    pods = get("pods", "")["items"]
    for part in WORKERS:
        name = "conversations-" + part
        deployment = get("deployment", name)
        spec, status = deployment["spec"], deployment["status"]
        desired = spec.get("replicas", 1)
        require(desired > 0 and status["observedGeneration"] == deployment["metadata"]["generation"]
                and all(status.get(k, 0) == desired for k in
                        ("updatedReplicas", "readyReplicas", "replicas", "availableReplicas"))
                and not status.get("unavailableReplicas"))
        key = part.split("-")[0]
        image = info["images"][key]
        repo, digest = image.split("@")
        container, = [x for x in spec["template"]["spec"]["containers"] if x["name"] == "conversations"]
        require(container["image"] in (image, repo + ":sha-" + manifest["source_sha"] + "@" + digest))
        counts[part] = desired
        if part in PARTS:
            slices = get("endpointslices", name)["items"]
            serving[part] = check_endpoints(name, slices, pods, image, desired)
    return dict(info, helm_values_sha256=helm_hash, replicas=counts, ready_endpoints=serving)
