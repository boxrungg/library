# BoxRun library copy

A read-only copy of BoxRun's online library (the COMMUNITY shelf, THIS WEEK, the starter set's routes and their ghosts), served by GitHub Pages at `https://boxrungg.github.io/library/`. BoxRun's save page reads it when `api.boxrun.gg` can't be reached or stalls, which happens on some networks that freeze connections to AWS.

- `build_copy.py` reads the answers from `https://api.boxrun.gg/v1` and writes each one byte for byte under `v1/`, at a file named by its request, with `manifest.json` (when it was built, each file's size and sha256).
- `.github/workflows/library.yml` runs it every hour and publishes the result to GitHub Pages as a Pages artifact (no commits, so nothing is kept in the repo's history). A failed run publishes nothing, so the last good copy stays up. A manual run with `force` publishes a deliberately trimmed shelf.
- Only public answers are copied: nothing per player, no counts, no writes. A copy can be up to an hour old.

Source and tests: the BoxRun repo's `tools/mirror/` and `api/tests/test_mirror.py` (private).

The copy refreshes every hour at minute 23 (UTC).
