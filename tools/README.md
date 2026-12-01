# Rebuild the Windows x64 ZIP

On Windows, obtain `python-3.14.10-embed-amd64.zip` from the Python release page and keep it alongside the project. The builder verifies the upstream archive against the immutable digest in the source. [Python 3.14.10 release](https://www.python.org/downloads/release/python-31410/)

```powershell
python tools/build_windows.py --runtime python-3.14.10-embed-amd64.zip --output Agent-Handoff-Relay-windows-x64.zip
```

The builder writes the ZIP only after validating the extracted files, the smoke suite and the portable demo with system Python removed from `PATH`. It prints the resulting SHA-256. The source allowlist and ordered ZIP entries make the build reproducible with the same Python and zlib versions.
