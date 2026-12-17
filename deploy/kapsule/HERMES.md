# Conversations delivery through Hermes

The new path is off by default. Keep `CONVERSATIONS_PRE_TAG_ENABLED` unset or false until the relay, registry access and authenticated recipe have passed independent review.

## Candidate

Only the repository variable `CONVERSATIONS_CANDIDATE_ENABLED=true` permits candidate preparation. It allows registry publication of scanned images, without creating a Git tag or enabling delivery. The separate `CONVERSATIONS_PRE_TAG_ENABLED` switch controls annotated releases. Disable candidate preparation by removing its variable.

A successful push to main may build the backend and frontend on a separate runner in the staging environment. Both scans must pass before registry authentication. The runner uploads only `candidate.json` as `conversations-staging-candidate-ATTEMPT`. The two digests identify the images reviewed by QA. The isolated candidate job deliberately keeps credentials out of PR validation.

## Protected tag

After QA has approved the exact scope and the owner has confirmed it once, the relay creates a protected annotated tag on the selected commit. Its message starts with `hermes-conversations-v1 ` followed by a single JSON object.

- Both environments require `repository`, `tag`, `source_sha`, `definition_sha`, `target`, `marker` and `digests`. The definition SHA identifies the reviewed coordinator on main. The opaque marker is 64 lowercase hex characters, independent of any private confirmation URL. The digests object contains only backend and frontend.
- Staging adds numeric `run_id`, `attempt` and `artifact_id`. The coordinator rechecks the successful push, the artifact digest, expiry and contents before copying by digest.
- Production adds `rc_tag` and `manifest_sha256` for the validated RC of the same version and commit. The coordinator checks the exact receipt and revocation through the existing validator rules.

The tag is a correlation record. Its content alone cannot prove a QA review or human authorization. Keep tag creation restricted. On a lost response, reconcile the existing immutable reference and run before any further action. Existing operator delivery and recovery still require their original checks.

## Verification

Run the three `test_hermes_*.py` modules and `test_release.py` from this directory. The fixtures simulate GitHub, registry and chart publication. The existing `confirm` command still checks Flux, Helm, the application and an authenticated recipe. Automatic issuance of a trusted receipt, post-deployment checks and chat notification require the operator-side integration.

A redelivery uses the original, receipted manifest. It checks the protected tag annotation against that manifest's coordinator revision, scope, deployment target and image digests, including when a later coordinator resumes the redelivery. The candidate ZIP may have expired. The redelivery stores the original scope separately from its own coordinator revision.
