Show History newest finished first, with local finish timestamps. Record finish times for failed and cancelled jobs as well as completed documents, and clear the timestamp when retrying.

Remove older database reservation migration, older preflight checkpoint reuse, missing job naming-rule and naming-context substitutions, and UI worker-count substitutions. Current checkpoint recovery and file protections remain intact. Older checkpoint versions rerun preflight.

Pull `ghcr.io/johnngone/rapidocr-pdf-pipeline:0.5.8` after publishing completes.
