"""The online library's read-only copy, for networks that freeze BoxRun's API (Russia; docs/BOXRUN-LIBRARY-COPY.md):
reads from the API every answer the save page's library and import jobs need, and writes each as a file under a path
taken from its request, byte for byte as the API sent it, with manifest.json (when it was built, every file's size
and sha256). The boxrungg/library repo's hourly Action (library.yml beside this file) runs it and publishes the
folder to GitHub Pages as a Pages artifact, https://boxrungg.github.io/library/. The save page (api/client/store.html,
COPY) reads a file from there when its API call fails as offline or stalls.

    python build_copy.py --out site [--api https://api.boxrun.gg/v1] [--previous <manifest URL>] [--force]

What it reads, nothing counted, written or per player (api/src/boxrun_api/app.py):
- GET /featured?count=0: THIS WEEK's code, the notice, the COMMUNITY shelf and the weekly board (the starter set is
  the shelf's featured list);
- for each route on the shelf, THIS WEEK's and the week's: GET /routes/<code>?count=0 (an import's unpinned fetch) and,
  when that version has a ghost, GET /routes/<code>.<v>/ghost?count=0 (the import's pinned ghost); the featured and the
  week's pinned version too (/routes/<code>.<v>, the week page's and THIS WEEK's imports) with its ghost;
- GET /weeks/<id> for the live week and last week, with no key (the read-only week page).
A pinned version's ghost never changes (the API serves it as immutable), so one the copy served now already holds
(--previous) is taken from there, checked against that manifest's sha256, and read from the API only when it's
missing or doesn't match: an hourly run reads about 120 small answers from the API, not 5 MB of ghosts.
?count=0 keeps the copy's runner (a new address each run) out of the players and the stats; the build stops before
its first route read when /health doesn't say the server takes it (x-boxrun-reads: count0), unless --no-count-check.

Fails safe (review w1039 1 and 4): /health or the featured answer failing, an odd featured answer, an empty shelf while
codes are on, a 4xx that isn't the API's own removed, held, not_found or off (an API Gateway 403, a wrong --api), more
than a tenth of the route, ghost and week reads failing (the network, a timeout, a 5xx or 429 after 3 tries, or an odd
answer), fewer routes written than half the shelf's codes, or (codes on, without --force) fewer than half the routes of
the copy served now (--previous) stops it with exit 1 and nothing written to --out, so the Action publishes nothing and
Pages keeps the last good copy. A route the API answers removed, held, not_found or off, and a read that keeps failing
while the rest come, is left out and listed in the manifest's left_out. --force is for a deliberate trim of the shelf.
Python's standard library only.
"""
import argparse
import concurrent.futures as cf
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request

API = "https://api.boxrun.gg/v1"
AGENT = "boxrun-library-copy"
TRIES, TIMEOUT, WORKERS = 3, 30, 4
LISTS = ("pick", "featured", "popular", "new", "samples")
LEAVE_OUT = ("removed", "held", "not_found", "off")       # the API's own refusals: the route isn't for the copy
FAIL_SHARE = 0.1                                           # more failed reads than this share stops the build
WEEK_ID = re.compile(r"\d{4}-\d\d-\d\d(-\d{1,3})?")      # whole ids only (fullmatch)


class Stop(Exception):
    """The build can't make a good copy: nothing is written."""


class Refused(Exception):
    """A 4xx (not 429), with the API's error code from its body when it has one."""
    def __init__(self, status, error=""):
        super().__init__("refused %d %s" % (status, error))
        self.status, self.error = status, error


class Failed(Exception):
    """A read that failed after its tries (the network, a timeout, a 5xx, a 429)."""


def copy_file(path):
    """The file of a request's answer (the save page's copyFile does the same): "/featured?count=0" is
    "v1/featured/count-0.json", "/routes/BR-ABCDEF.3/ghost" is "v1/routes/BR-ABCDEF.3/ghost.json"."""
    p, _, q = path.partition("?")
    return "v1" + p + ("/" + q.replace("=", "-").replace("&", "_") if q else "") + ".json"


def read(api, path, uncounted=False, headers=False):
    """GET api+path: its body as bytes (and its headers). A 4xx raises Refused; the network, a timeout, a 5xx or a 429
    are tried again (1 s, then 4 s), then raise Failed."""
    url = api + path + (("&" if "?" in path else "?") + "count=0" if uncounted else "")
    last = None
    for n in range(1, TRIES + 1):
        try:
            req = urllib.request.Request(url, headers={"user-agent": AGENT, "accept": "application/json"})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                body = r.read()
                return (body, dict((k.lower(), v) for k, v in r.headers.items())) if headers else body
        except urllib.error.HTTPError as e:
            if 400 <= e.code < 500 and e.code != 429:
                try:
                    error = json.loads(e.read()).get("error") or ""
                except Exception:
                    error = ""
                raise Refused(e.code, error if isinstance(error, str) else "")
            last = "%s answered %d" % (path, e.code)
        except Exception as e:                     # the network, a timeout, a body cut off
            last = "%s: %s" % (path, e)
        if n < TRIES:
            time.sleep(n * n)
    raise Failed(last)


def plan(featured):
    """From the featured answer: the shelf's codes (in the answer's order) and the pinned (code, version) pairs."""
    codes, pinned = [], []
    shelf = featured.get("shelf") or {}
    for k in LISTS:
        for c in shelf.get(k) or []:
            if isinstance(c, dict) and isinstance(c.get("code"), str) and c["code"] not in codes:
                codes.append(c["code"])
    week = (featured.get("board") or {}).get("week") or {}
    for code, v in ((featured.get("code"), featured.get("version")), (week.get("code"), week.get("version"))):
        if isinstance(code, str) and isinstance(v, int):
            if code not in codes:
                codes.append(code)
            if (code, v) not in pinned:
                pinned.append((code, v))
    weeks = [w for w in (week.get("id"), ((featured.get("board") or {}).get("last") or {}).get("id"))
             if isinstance(w, str) and WEEK_ID.fullmatch(w)]
    return [c for c in codes if valid(c)], [p for p in pinned if valid(p[0])], weeks


def valid(code):
    return len(code) == 9 and code.startswith("BR-") and code[3:].isalnum() and code[3:].upper() == code[3:]


def carried(previous, path):
    """A ghost answer from the copy served now (previous: its manifest, with "url" where it was read), when it holds
    one whose bytes match its sha256; else None."""
    f = previous and (previous.get("files") or {}).get(path)
    if not f or not previous.get("url"):
        return None
    try:
        url = previous["url"].rsplit("/", 1)[0] + "/" + f["file"]
        with urllib.request.urlopen(urllib.request.Request(url, headers={"user-agent": AGENT}), timeout=TIMEOUT) as r:
            body = r.read()
        return body if hashlib.sha256(body).hexdigest() == f["sha256"] else None
    except Exception:
        return None


def checked(path, body):
    """Whether an answer is what its request asks for (review w1039 5): a route or ghost of the code (and version) in
    its path, a ghost with its recording, a week page of its week."""
    try:
        b = json.loads(body)
        parts = path.split("/")
        if parts[1] == "weeks":
            return b.get("id") == parts[2]
        code, _, v = parts[2].partition(".")
        if b.get("code") != code or not isinstance(b.get("version"), int) or (v and b["version"] != int(v)):
            return False
        if path.endswith("/ghost"):
            return isinstance(b.get("botrec"), str) and b["botrec"].startswith("BOTREC.")
        return isinstance(b.get("br1"), str) and isinstance(b.get("sum"), str)
    except Exception:
        return False


def build(api, previous=None, count_check=True, workers=WORKERS, force=False):
    """Every answer as {request path: bytes}, what was left out ({path: status or why}), and how many routes."""
    if count_check:
        try:
            _, hh = read(api, "/health", headers=True)
        except (Refused, Failed) as e:
            raise Stop("/health: %s" % e)
        if hh.get("x-boxrun-reads") != "count0":
            raise Stop("the API counts route reads as players (no x-boxrun-reads: count0 on /health): deploy the server"
                       " with ?count=0 first")
    files, left = {}, {}
    try:
        files["/featured?count=0"] = raw = read(api, "/featured?count=0")
    except Refused as e:
        raise Stop("the featured answer was refused (%d)" % e.status)
    except Failed as e:
        raise Stop(str(e))
    try:
        featured = json.loads(raw)
        assert isinstance(featured, dict) and featured.get("codes") in ("on", "off")
    except Exception:
        raise Stop("an odd featured answer")
    codes, pinned, weeks = plan(featured)
    if not codes and featured.get("codes") == "on":
        raise Stop("an empty shelf while codes are on")
    codes_on = featured.get("codes") == "on"
    # (review w1039 1) codes off empties the shelf on purpose, and --force passes a deliberate trim
    if codes_on and not force and previous and previous.get("routes", 0) >= 10 and len(codes) * 2 < previous["routes"]:
        raise Stop("%d routes on the shelf, the copy served now has %d (--force for a deliberate trim)" % (
            len(codes), previous["routes"]))
    failed = []

    def one(path, uncounted=True):
        kept = carried(previous, path) if path.endswith("/ghost") else None
        if kept is not None:
            return path, kept, None
        try:
            body = read(api, path, uncounted)
        except Refused as e:
            if e.error in LEAVE_OUT:
                return path, None, e.status
            raise Stop("%s refused %d %s (not the API's own refusal)" % (path, e.status, e.error or "without an error code"))
        except Failed as e:
            failed.append(path)
            return path, None, "failed: %s" % e
        if not checked(path, body):
            failed.append(path)
            return path, None, "failed: an odd answer"
        return path, body, None

    def run(paths, uncounted=True):
        with cf.ThreadPoolExecutor(workers) as pool:
            return list(pool.map(lambda p: one(p, uncounted), paths))

    ghosts = []
    route_paths = ["/routes/" + c for c in codes] + ["/routes/%s.%d" % p for p in pinned]
    for path, body, status in run(route_paths):
        if body is None:
            left[path] = status
            continue
        files[path] = body
        r = json.loads(body)                    # checked() parsed it
        if r.get("ghost"):
            g = "/routes/%s.%d/ghost" % (r["code"], int(r["version"]))
            if g not in ghosts:
                ghosts.append(g)
    for path, body, status in run(ghosts):
        if body is None:
            left[path] = status
        else:
            files[path] = body
    for path, body, status in run(["/weeks/" + w for w in weeks], uncounted=False):
        if body is None:
            left[path] = status
        else:
            files[path] = body
    reads = len(route_paths) + len(ghosts) + len(weeks)
    if len(failed) > FAIL_SHARE * reads:
        raise Stop("%d of %d reads failed (%s ...)" % (len(failed), reads, ", ".join(failed[:3])))
    routes = sum(1 for p in files if p.startswith("/routes/") and "/ghost" not in p and p.count(".") == 0)
    if codes_on and routes * 2 < len(codes):
        raise Stop("%d routes written for %d on the shelf" % (routes, len(codes)))
    return files, left, routes


def write(out, files, left, routes, api, now=None):
    """The copy in out (replaced whole): each answer at copy_file(its path), manifest.json, .nojekyll."""
    tmp = tempfile.mkdtemp(prefix="copy-", dir=os.path.dirname(os.path.abspath(out)) or ".")
    try:
        man = {"built": int(now if now is not None else time.time()), "api": api, "routes": routes,
               "bytes": sum(len(b) for b in files.values()), "files": {}, "left_out": left}
        for path, body in sorted(files.items()):
            f = os.path.join(tmp, *copy_file(path).split("/"))
            os.makedirs(os.path.dirname(f), exist_ok=True)
            with open(f, "wb") as fh:
                fh.write(body)
            man["files"][path] = {"file": copy_file(path), "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}
        with open(os.path.join(tmp, "manifest.json"), "w", encoding="utf-8", newline="\n") as fh:
            json.dump(man, fh, indent=1, sort_keys=True)
            fh.write("\n")
        open(os.path.join(tmp, ".nojekyll"), "w").close()      # serve every file as it is (no Jekyll build)
        if os.path.exists(out):
            shutil.rmtree(out)
        os.replace(tmp, out)
        return man
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def previous_manifest(url):
    """The manifest of the copy served now, or None (none yet, or unreachable: the shelf checks alone then)."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"user-agent": AGENT}), timeout=TIMEOUT) as r:
            m = json.loads(r.read())
        return dict(m, url=url) if isinstance(m, dict) else None
    except Exception:
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--api", default=API)
    ap.add_argument("--out", required=True, help="the folder to write the copy to (replaced whole on success)")
    ap.add_argument("--previous", help="the manifest.json URL of the copy served now (fewer than half its routes stops)")
    ap.add_argument("--no-count-check", action="store_true", help="read routes without checking /health (local tests)")
    ap.add_argument("--force", action="store_true", help="publish a shelf under half the copy served now (a deliberate trim)")
    a = ap.parse_args(argv)
    try:
        prev = previous_manifest(a.previous) if a.previous else None
        files, left, routes = build(a.api.rstrip("/"), prev, not a.no_count_check, force=a.force)
        man = write(a.out, files, left, routes, a.api)
    except Stop as e:
        print("copy not built: %s (the copy served now stays)" % e, file=sys.stderr)
        return 1
    print("copy built: %d routes, %d files, %d bytes, %d left out%s" % (
        routes, len(man["files"]), man["bytes"], len(left),
        "".join("\n  left out %s (%s)" % (p, s) for p, s in sorted(left.items()))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
