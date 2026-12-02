# ACL 2027 paper review memory, v4

Offline assembly attempts v2 and v3 ended with SIGKILL (-9) without a Python
traceback. The v3 telemetry approached the 2 GiB cgroup limit; its cgroup OOM
counters remained zero, so the signal's origin is not established. Preserve
both attempts and their partial products.

The PDF contact sheet previously retained full-resolution floating-point PNG
arrays in the PDF backend. Bound each contact-sheet raster to 1400 x 1000
pixels in RGB before embedding it. Publication PNG and PDF assets, source
outcomes, acquisition protocols, statistics, CSV and LaTeX tables are unchanged.
Pin Pillow in the exported CPU reproduction requirements. Tests check size,
aspect ratio, colors, and unchanged publication input bytes.

Use fresh v4 output and service directories. Regenerate on CPU, compare every
CSV and LaTeX table byte for byte, validate PNG/PDF files, SHA256 manifests and
ZIP members, then inspect the final review. This is an analysis checkpoint;
it does not authorize acquisition or claim full E7 completion.
