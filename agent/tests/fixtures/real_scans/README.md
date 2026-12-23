# Real scans (regression data for the crawler)

Recorder-format scans of the real application, gzip-compressed (read with `gzip.open(path, "rt", encoding="utf-8")`).
Added by the supervisor after reviewing M1; do not edit or delete.

| File | What it is |
|---|---|
| `home_load1.scan.json.gz`, `home_load2.scan.json.gz` | The same home page loaded twice, minutes apart, **no action in between**. The page shows rotating product recommendations, so product tiles/links differ between the two loads. The two scans are the *same state*. |
| `popup_closed.scan.json.gz`, `popup_open.scan.json.gz` | A page before and after its country-selector dialog was opened. Two *different states*; the change is a dialog opening. |
