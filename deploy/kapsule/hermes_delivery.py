"""Protected tag binding for the two Conversations images. No deployment authority."""

import hashlib
import json
import re

PREFIX = "hermes-conversations-v1 "
IMAGES = ("backend", "frontend")
REGISTRY = "rg.fr-par.scw.cloud/assistant-rh-staging"
REPOSITORY = "DGAFP/conversations"
SHA = re.compile("[0-9a-f]{40}")
DIGEST = re.compile("sha256:[0-9a-f]{64}")


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def unique_pairs(items):
    result = dict(items)
    require(len(items) == len(result), "Duplicate keys")
    return result


def selection(annotation, tag, sha, prod, definition_sha):
    require(annotation.startswith(PREFIX), "Unrecognized Hermes annotation")
    scope = json.loads(annotation[len(PREFIX) :], object_pairs_hook=unique_pairs)
    fields = {"repository", "source_sha", "tag", "target", "digests", "marker", "definition_sha"}
    fields |= {"rc_tag", "manifest_sha256"} if prod else {"run_id", "attempt", "artifact_id"}
    require(type(scope) is dict and set(scope) == fields, "Unexpected annotation fields")
    require(
        scope["repository"] == REPOSITORY
        and scope["source_sha"] == sha
        and SHA.fullmatch(sha)
        and scope["tag"] == tag,
        "Release identity mismatch",
    )
    require(scope["target"] == ("production" if prod else "staging"), "Target mismatch")
    require(re.fullmatch("[0-9a-f]{64}", scope["marker"]), "Missing correlation marker")
    require(
        SHA.fullmatch(definition_sha) and scope["definition_sha"] == definition_sha,
        "The reviewed workflow revision changed",
    )
    hashes = scope["digests"]
    require(
        type(hashes) is dict
        and set(hashes) == set(IMAGES)
        and all(DIGEST.fullmatch(hashes[n]) for n in IMAGES),
        "Invalid image identities",
    )
    if prod:
        require(
            re.fullmatch(re.escape(tag) + r"-rc\.[1-9][0-9]*", scope["rc_tag"])
            and re.fullmatch("[a-f0-9]{64}", scope["manifest_sha256"]),
            "Invalid RC identity",
        )
    else:
        for field in ("run_id", "attempt", "artifact_id"):
            require(type(scope[field]) is int and 0 < scope[field] < 10**20, "Invalid run identity")
    return scope


def annotation_for(get, tag, sha):
    ref = get("git/ref/tags/" + tag)["object"]
    if ref["type"] == "commit":
        require(ref["sha"] == sha, "Tag target mismatch")
        return None
    require(ref["type"] == "tag" and SHA.fullmatch(ref["sha"]), "Unexpected tag object")
    annotated = get("git/tags/" + ref["sha"])
    require(
        annotated["tag"] == tag
        and annotated["object"]["type"] == "commit"
        and annotated["object"]["sha"] == sha,
        "Ambiguous annotated tag",
    )
    text = annotated["message"].strip()
    if text.lower().startswith("hermes"):
        require(text.startswith(PREFIX), "Unknown Hermes annotation")
        return text
    return None


def resolve(scope, read_candidate, load_release, read_manifest, receipt, serialized):
    sha = scope["source_sha"]
    if scope["target"] == "production":
        record = load_release(scope["rc_tag"])
        candidate = read_manifest(record)
        require(
            candidate["source_sha"] == sha
            and candidate["target"] == "staging"
            and candidate["tag"] == scope["rc_tag"]
            and hashlib.sha256(serialized(candidate)).hexdigest() == scope["manifest_sha256"]
            and receipt(record, candidate),
            "Missing, revoked or divergent staging proof",
        )
    else:
        candidate = read_candidate(scope)
        require(
            candidate["repository"] == REPOSITORY
            and candidate["source_sha"] == sha
            and candidate["definition_sha"] == sha
            and candidate["target"] == "staging"
            and candidate["run_id"] == scope["run_id"]
            and candidate["run_attempt"] == scope["attempt"],
            "Candidate does not match the run",
        )
    for name in IMAGES:
        require(
            candidate[name]["repository"] == REGISTRY + "/conversations-" + name
            and candidate[name]["digest"] == scope["digests"][name],
            "Image mismatch",
        )
    return candidate


def check_saved(manifest, scope):
    require(manifest.get("hermes") == scope, "Existing delivery has a different approval")
    if scope is not None:
        for name in IMAGES:
            require(manifest[name]["digest"] == scope["digests"][name], "Saved image changed")


def load_candidate(scope):
    """Use only the named successful push and its single non-expired artifact."""
    import io
    import os
    import stat
    import urllib.parse
    import urllib.request
    import zipfile
    from datetime import datetime, timezone

    run = scope["run_id"]
    attempt = scope["attempt"]
    artifact = scope["artifact_id"]
    sha = scope["source_sha"]
    name = f"conversations-staging-candidate-{attempt}"
    base = f"https://api.github.com/repos/{REPOSITORY}/actions/"

    class Redirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            url = urllib.parse.urlsplit(newurl)
            require(
                url.scheme == "https"
                and url.hostname
                and not url.username
                and not url.password
                and not url.port
                and not url.fragment
                and url.hostname.endswith(
                    (".blob.core.windows.net", ".actions.githubusercontent.com")
                ),
                "Unexpected artifact redirect",
            )
            return urllib.request.Request(newurl)

    def read(path, binary=False):
        request = urllib.request.Request(base + path)
        request.add_unredirected_header("Authorization", "Bearer " + os.environ["GH_TOKEN"])
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), Redirect())
        limit = 16384 if binary else 1048576
        with opener.open(request, timeout=30) as response:
            require(binary or response.url == request.full_url, "Unexpected API redirect")
            data = response.read(limit + 1)
        require(len(data) <= limit, "Metadata too large")
        return data if binary else json.loads(data, object_pairs_hook=unique_pairs)

    workflow = read("workflows/kapsule-staging.yml")
    require(workflow["path"] == ".github/workflows/kapsule-staging.yml", "Invalid workflow")
    records = [read(f"runs/{run}"), read(f"runs/{run}/attempts/{attempt}")]
    repo_id = records[0]["repository"]["id"]
    for row in records:
        require(
            row["id"] == run
            and row["run_attempt"] == attempt
            and row["head_sha"] == sha
            and row["head_branch"] == "main"
            and row["event"] == "push"
            and row["workflow_id"] == workflow["id"]
            and row["path"] == workflow["path"]
            and row["status"] == "completed"
            and row["conclusion"] == "success"
            and all(
                row[k]["full_name"] == REPOSITORY and row[k]["id"] == repo_id
                for k in ("repository", "head_repository")
            ),
            "Run mismatch",
        )
    listing = read(f"runs/{run}/artifacts?name={name}&per_page=2")
    require(listing["total_count"] == len(listing["artifacts"]) == 1, "Ambiguous candidate")
    item = listing["artifacts"][0]
    origin = item["workflow_run"]
    expiry = datetime.fromisoformat(item["expires_at"].replace("Z", "+00:00"))
    require(
        item["name"] == name
        and item["id"] == artifact
        and item["expired"] is False
        and expiry > datetime.now(timezone.utc)
        and origin["id"] == run
        and origin["head_sha"] == sha
        and origin["head_branch"] == "main"
        and origin["repository_id"] == origin["head_repository_id"] == repo_id,
        "Candidate expired or substituted",
    )
    archive = read(f"artifacts/{artifact}/zip", binary=True)
    require(item["digest"] == "sha256:" + hashlib.sha256(archive).hexdigest(), "Archive changed")
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        (entry,) = bundle.infolist()
        require(
            entry.orig_filename == entry.filename == "candidate.json"
            and stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG)
            and entry.file_size <= 16384
            and not entry.flag_bits & 1,
            "Unsafe candidate",
        )
        data = json.loads(bundle.read(entry), object_pairs_hook=unique_pairs)
    expected = manifest_for(sha, run, attempt, scope["digests"])
    require(
        type(data) is dict
        and data == expected
        and type(data["run_id"]) is int
        and type(data["run_attempt"]) is int,
        "Candidate differs from the tag",
    )
    return data


def manifest_for(sha, run, attempt, hashes):
    require(SHA.fullmatch(sha) and run > 0 and attempt > 0, "Invalid source")
    require(all(DIGEST.fullmatch(hashes[n]) for n in IMAGES), "Invalid image digest")
    return dict(
        kind="conversations.staging.candidate.v1",
        target="staging",
        repository=REPOSITORY,
        source_sha=sha,
        definition_sha=sha,
        run_id=run,
        run_attempt=attempt,
        **{n: dict(repository=REGISTRY + "/conversations-" + n, digest=hashes[n]) for n in IMAGES},
    )


if __name__ == "__main__":
    import os
    from pathlib import Path

    env = os.environ
    require(
        env["GITHUB_REPOSITORY"] == REPOSITORY
        and env["GITHUB_REF"] == "refs/heads/main"
        and env["GITHUB_EVENT_NAME"] == "push",
        "Candidate outside protected main",
    )
    manifest = manifest_for(
        env["GITHUB_SHA"],
        int(env["GITHUB_RUN_ID"]),
        int(env["GITHUB_RUN_ATTEMPT"]),
        {name: env[name.upper() + "_DIGEST"] for name in IMAGES},
    )
    Path("candidate.json").write_text(json.dumps(manifest, sort_keys=True) + "\n")
