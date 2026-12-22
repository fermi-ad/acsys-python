# Accept the opt-in GraphQL preview

The release decision is about installing the Python client and opting into **read-only live DPM acquisition**. ACNET stays the default. Passing these checks is not approval to remove ACNET, publish a package or enable settings.

See the [proposed release notes](preview-release-notes.md) for changes and rollback.

## Required evidence for one candidate

Record the Git SHA and SHA-256 of the wheel under review. Treat a rebuilt wheel as a new artifact. Keep pending or failed results visible. Do not substitute a successful check of a different build.

| Gate | Pass condition | Evidence owner |
| --- | --- | --- |
| Compatibility | The [Python matrix](python-support.md) and installed-wheel job pass. Offline tests cover routing, caller tags, status replies, bounded cancellation, restart and rejecting historical sources. The installed wheel excludes device-specific write helpers. | Maintainer, hosted CI |
| Application | A reviewer exercises one existing read-only application pattern against the installed wheel, records any source changes and verifies rollback. Script and native async usage are documented in the [migration guide](migration.md). | Application owner |
| Site | An authorized operator verifies a GraphQL handshake, a known scalar and a nonempty waveform in one bounded acquisition using the candidate. Specify a freshness threshold appropriate to the selected fixtures before running. Record whether each type and timestamp met expectations. | Site operator, outside CI |
| Claims | Reviewers confirm the [known gaps](backend-contract.md) and [EPICS coverage](epics.md) match the evidence. Do not claim live text support without a verified string fixture. Review login storage and deployment requirements separately before shipping login tooling. | Library and identity owners |
| Release | Independent integrated review and human sign-off are recorded, including disposition of blockers, version, distribution permissions and source of the approved artifacts. | Release owner |

New public history APIs, DRF source translation, general GraphQL writes, live text or structured-data parity, and ACNET retirement are not gates for this narrow preview. Track them separately. See the [history proposal](history-api-proposal.md).

## Run the site check manually

Keep hosted CI offline with respect to accelerator services. Do not connect a GitHub runner to the site network, pass site credentials to CI or run a pull request's code automatically on a site host. CI tests the runner with mocks only.

1. Review the exact source and dependencies. On a site-approved workstation, use a clean virtual environment outside the checkout. Verify the candidate wheel digest against the release owner's record. Install the approved wheel with its `graphql` extra from an approved source. Use the reviewed `examples/site_acceptance.py` from the same revision.
2. Run `acsys --version` and `acsys doctor`. Confirm the intended interpreter. Set `ACSYS_GRAPHQL_URL` in this shell to the approved secure subscription URL. Run `acsys doctor --network`. An acknowledgment is not device access or authorization.
3. Choose approved read-only fixtures locally. Replace the shell variables below with a known scalar, a waveform and the agreed maximum age in seconds. Do not use stale fixtures to certify freshness. Run from outside the checkout with the candidate interpreter on Linux:

   ```bash
   timeout -k 3s 30s python -I "$REVIEWED_SCRIPT" --site-read \
     --endpoint "$ACSYS_GRAPHQL_URL" --scalar "$SCALAR_DRF" \
     --waveform "$WAVEFORM_PV" --max-age "$MAX_AGE_SECONDS"
   ```

4. Require a zero exit and one matching result for every requested tag. A status, timeout, mismatch or missing reply is not a pass. Investigate before repeating. For optional text validation, use `--text` with a separately confirmed text fixture. Do not infer type from the name.
5. Keep the detailed record on site: candidate identifiers, UTC time, Python version, fixture aliases, expected types and age limits, outcome and reviewer. Share only an approved summary with the PR. Exclude actual device names, values, URLs and credentials. If the site is unavailable, record **not run**, not success.

The site script checks a snapshot, not sustained sampling, authorization or archive provenance. A separate [bounded history check](history.md) is exploratory and does not satisfy the site gate.
