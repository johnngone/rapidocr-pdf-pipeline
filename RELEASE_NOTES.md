Add automatic resource sizing and protected Manual limits. Reserve RAM and GPU headroom before admitting documents, learn aggregate workload peaks, and expose limits, retry delays, and resource adjustments in Settings and job details.

Recover memory pressure from page checkpoints with reduced parallelism and bounded retries. Repeated pressure pauses the document for Resume without pausing the queue or changing OCR quality. Auto can fall back to CPU after repeated GPU allocation failures.

Replace GPU shared-memory page transfers with a bounded pipe transfer, avoiding worker crashes when the container shared-memory mount is too small. Serialize upload ingestion and queue actions, retain failed upload selections, prevent duplicate submissions, and keep pause changes independent of other settings.

Validated with 154 passing tests (one optional test skipped), desktop/mobile browser checks, and an isolated GPU ingest/upload/output/archive recovery test. Privacy checks passed. Resource estimates protect application admission; they are not operating-system memory caps.

Pull `ghcr.io/johnngone/rapidocr-pdf-pipeline:0.5.10` after publishing completes.
