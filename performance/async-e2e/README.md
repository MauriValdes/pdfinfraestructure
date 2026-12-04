# A27 async Vegeta harness

Run evidence and the A27 V0–V5 results:
[`A27_RESULTS.md`](A27_RESULTS.md).

This minimal replacement is used because the `performance/async-e2e/` harness
described in the acceptance plan was absent from the published candidate and
all inspected local copies. It is scoped to the disposable Compose project
`stage7b1-a27-20261204`; it does not operate Compose or clean up containers.
Only use it with a fresh database and a host-only entrypoint.

The generator writes one-page synthetic PDFs. Corpus **D** has unique bytes and
checksums; **I** contains byte-identical copies. It creates multipart JSON
targets for Vegeta. The attack command saves the native Vegeta binary, a native
JSON report, aggregate HTTP/state metrics, queue samples, and bounded
`docker stats` plus WSL host CPU/memory samples. IDs and PDF bodies are not
written to the summary.
Mongo snapshots use the candidate's read/write application identity from
inside the CRUD container, limited to checksums generated for that run.

Example from WSL/Linux:

```sh
python3 performance/async-e2e/harness.py generate \
  --output /tmp/a27/V0-D --run-id V0 --distinct 10 --identical 1
python3 performance/async-e2e/harness.py attack \
  --corpus /tmp/a27/V0-D --output /tmp/a27/results/V0 \
  --profile V0 --mode D --rate 1/s --duration 10s \
  --expected-unique 10 --drain-timeout 300
```

Each profile must use a fresh corpus/run ID. Do not rerun with a previously
persisted checksum: the harness refuses to treat an existing document as a
new receipt. A profile is drained only when every expected checksum has a
terminal `completed` or `failed` record. Queue wait and created-to-completed
time use Mongo timestamps; extraction-only duration is reported as unavailable
because the candidate does not expose reliable per-extraction timestamps.
Rates and durations are experimental inputs, not SLOs.
The installed Vegeta version accepts integer request counts per interval
(such as `2/s`); fractional forms such as `1.5/s` are rejected.

Within each profile the driver automates Vegeta, sampling, and drain polling.
Compose scaling/profile transitions remain operator-gated so health and
recovery can be verified before the next load. V5 interruption targets only a
named replica in this disposable project and restores it immediately.
