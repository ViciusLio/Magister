# Magister SDLC pack

Reference line **`change_request_to_pr`**: a ticket becomes a pull request, with a person
approving the spec, the code and the release. Design and limits: [ADR 0010](../../docs/adr/0010-sdlc-pack-change-request-to-pr.md).

```
ticket ─ spec ─ [gate_spec] ─ patch ─ [gate_code] ─ sandbox_test ─ review ─ change_summary ─ [gate_release] ─ open_pr
```

## Try it (offline, no keys)

```bash
pip install -e . -e packs/sdlc
magister demo sdlc --persona careful      # rejects a patch that drops rounding; the fix ships as a PR
magister demo sdlc --persona rubberstamp  # approves everything; the failing patch is still refused
```

The PR is written to `bitbucket_outbox/SHOP-142.pr.json` in the demo folder (a stand-in for
Bitbucket). The original repository copy is never modified.

## Guarantees in this line
- Agents may only touch files the ticket allows; unsafe paths are refused.
- Checks run on a throw-away copy; `open_pr` refuses if checks failed or the patch differs from
  the one tested and approved.
- The release gate reviews a deterministic summary, not an AI verdict; the AI review is advisory.

**Not a sandbox:** the check subprocess runs as your user (ADR 0010). Do not run untrusted
repositories with live models until out-of-process handlers exist.
