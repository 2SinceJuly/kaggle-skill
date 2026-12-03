"""Search reusable evidence cards and take private, read-only snapshots of their sources."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import tempfile
import time
from urllib.parse import urlsplit

LIBRARY = Path(__file__).resolve().parents[1] / "library"
CACHE = Path.home() / ".cache" / "kaggle-racecraft" / "public-sources"
FIELDS = ("competition", "title", "url", "author", "kind", "evidence", "methods", "lesson", "applicability")


def records():
    unique = {}
    for source in sorted(LIBRARY.glob("records-*.jsonl")):
        for lineno, line in enumerate(source.read_text().splitlines(), 1):
            if not line.strip():
                continue
            record = json.loads(line)
            if any(not record.get(field) for field in FIELDS):
                raise ValueError(f"Incomplete evidence card at {source.name}:{lineno}")
            if record["kind"] not in ("solution", "discussion") or not isinstance(record["methods"], list):
                raise ValueError(f"Unexpected record type at {source.name}:{lineno}")
            unique.setdefault(record["url"].rstrip("/"), record)
    return list(unique.values())


def search(terms, limit=8):
    terms = {s.strip().casefold() for s in terms if s.strip()}
    matches = []
    for record in records():
        topic = " ".join([record["competition"], record["title"], record["author"], *record["methods"]]).casefold()
        detail = " ".join([record["lesson"], record["applicability"], record["evidence"]]).casefold()
        competition = record["competition"].casefold()
        relevance = sum(12 * (t == competition) + 7 * (t in competition) + 3 * (t in topic) + (t in detail) for t in terms)
        if relevance or not terms:
            matches.append((relevance, record))
    matches.sort(key=lambda row: (-row[0], row[1].get("placement") or 100_000, row[1]["url"]))
    return [r for _, r in matches[:limit]]


def source_key(url):
    return hashlib.sha256(url.encode()).hexdigest()[:24]


def github_snapshot(parts, temp):
    import os
    import subprocess
    from urllib.parse import quote, unquote

    import requests

    if len(parts) < 2 or not all(
        re.fullmatch(r"[\w.-]+", bit) and bit not in {".", ".."} for bit in parts[:2]
    ):
        raise ValueError("Invalid GitHub repository")
    organization, name = parts[:2]
    repo = f"https://github.com/{organization}/{name}"
    endpoint = f"https://api.github.com/repos/{organization}/{name}"
    route, ref = "repository", "HEAD"
    source_path = []
    if len(parts) > 2:
        if len(parts) < 4 or parts[2] not in {"tree", "blob"}:
            raise ValueError("Expected a GitHub repository, tree or blob URL")
        route, ref = parts[2], unquote(parts[3])
        source_path = [unquote(component) for component in parts[4:]]
        if not ref or (route == "blob" and not source_path) or any(
            bit in {"", ".", "..", ".git"} or "/" in bit or "\\" in bit or "\x00" in bit
            for bit in source_path
        ):
            raise ValueError("Invalid GitHub source path")
    sess = requests.Session()

    def api_json(path, **kwargs):
        response = sess.get(f"{endpoint}/{path}", timeout=25, **kwargs)
        response.raise_for_status()
        return response.json()

    scope = "/".join(source_path)
    directory = source_path[:-1] if route == "blob" else source_path

    def api_entries():
        revision = api_json(f"commits/{quote(ref, safe='')}")
        commit = revision["sha"]
        tree_sha = revision["commit"]["tree"]["sha"]
        if not re.fullmatch(r"[0-9a-f]{40}", tree_sha):
            raise ValueError("No verifiable tree")
        for component in directory:
            entries = api_json(f"git/trees/{tree_sha}")["tree"]
            branch = next((entry for entry in entries if entry["path"] == component and entry["type"] == "tree"), None)
            if branch is None or not re.fullmatch(r"[0-9a-f]{40}", branch["sha"]):
                raise ValueError("GitHub source directory is absent at the pinned revision")
            tree_sha = branch["sha"]
        tree = api_json(f"git/trees/{tree_sha}", params={"recursive": "1"} if route != "blob" else None)
        entries = [dict(entry, path="/".join((*directory, entry["path"]))) for entry in tree["tree"]]
        return commit, entries

    def git_entries():
        # The public Git transport can enumerate a commit without downloading its blobs.
        with tempfile.TemporaryDirectory(prefix="racecraft-public-git-") as staging:
            command = ["git", "-C", staging, "-c", "credential.helper=", "-c", "http.extraHeader=",
                       "-c", "http.version=HTTP/1.1", "--literal-pathspecs"]
            env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}

            def git(*args):
                result = subprocess.run([*command, *args], env=env, capture_output=True, timeout=25)
                result.check_returncode()
                return result.stdout

            git("init", "--bare", "--quiet")
            git("fetch", "--quiet", "--depth=1", "--filter=blob:none", "--no-tags",
                "--no-recurse-submodules", "--", repo, ref)
            commit = git("rev-parse", "--verify", "FETCH_HEAD^{commit}").decode().strip()
            tree = git("ls-tree", "-r", "-z", commit, "--", *([scope] if scope else []))
        entries = []
        for record in tree.rstrip(b"\0").split(b"\0") if tree else []:
            metadata, path = record.split(b"\t", 1)
            mode, kind, digest = metadata.decode().split()
            entries.append({"path": os.fsdecode(path), "mode": mode, "type": kind, "sha": digest})
        return commit, entries

    retrieval = "api"
    try:
        commit, entries = api_entries()
    except requests.RequestException:
        retrieval = "git"
        commit, entries = git_entries()
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("No verifiable revision")
    if route == "blob":
        entries = [entry for entry in entries if entry["path"] == scope]
    elif scope:
        entries = [entry for entry in entries if entry["path"].startswith(scope + "/")]
    files = [entry for entry in entries if entry["type"] == "blob" and entry["mode"] != "120000"
             and 0 < entry.get("size", 1) <= 2_000_000]

    def priority(f):
        path = Path(f["path"])
        return (0 if re.search("readme|license|copying", path.name, re.I) else 1, len(path.parts), path.as_posix())

    def read_blob(url, size, headers=None):
        with sess.get(url, timeout=20, headers=headers, stream=True) as response:
            response.raise_for_status()
            data = bytearray()
            for block in response.iter_content(64 * 1024):
                data.extend(block)
                if len(data) > size:
                    raise OverflowError("Response exceeds the Git blob size limit")
        return data

    def matches_blob(data, entry):
        git_hash = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        return len(data) == entry.get("size", len(data)) and git_hash == entry["sha"]

    files.sort(key=priority)
    count = 0
    total = 0
    for f in files:
        rel = Path(f["path"])
        doc = re.match(r"(readme|licen[cs]e|copying)", rel.name, re.I)
        if not doc and rel.name != "requirements.txt" and rel.suffix.lower() not in {
            ".py", ".ipynb", ".r", ".yaml", ".yml", ".toml", ".md",
        }:
            continue
        if rel.is_absolute() or ".." in rel.parts or ".git" in rel.parts or not re.fullmatch(r"[0-9a-f]{40}", f["sha"]):
            continue
        if count >= 30:
            break
        if total + f.get("size", 0) > 6_000_000:
            continue
        limit = min(f.get("size", 2_000_000), 6_000_000 - total)
        url = f"https://raw.githubusercontent.com/{organization}/{name}/{commit}/{quote(rel.as_posix())}"
        try:
            blob = read_blob(url, limit)
        except OverflowError:
            if retrieval == "git":
                continue
            blob = b""
        except requests.RequestException:
            blob = b""
        if not matches_blob(blob, f):
            if retrieval == "api":
                blob = read_blob(f"{endpoint}/git/blobs/{f['sha']}", limit, {"Accept": "application/vnd.github.raw+json"})
            else:
                blob = read_blob(url, limit)
        if not matches_blob(blob, f):
            raise ValueError("Git blob checksum mismatch")
        local = temp / "repo" / rel
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(blob)
        total += len(blob)
        count += 1
    if not count:
        raise ValueError("No source documents retrieved")
    return {"kind":"github-source-excerpts", "repository":repo, "commit":commit, "ref":ref,
            "path":scope or None, "files":count, "retrieval":retrieval}


def manual_writeup(url, topic_id):
    parsed = urlsplit(url)
    return (parsed.hostname in {"kaggle.com", "www.kaggle.com"}
            and "/writeups/" in parsed.path
            and not (type(topic_id) is int and topic_id > 0))


def snapshot(url, topic_id, cache, version=None, expected_sha=None):
    if manual_writeup(url, topic_id):
        raise ValueError("No numeric topic_id for this writeup. Open the URL manually or pass a verified /discussion/<id> URL.")
    key = source_key(f"{url}#version={version}" if version else url)
    target = cache / key
    if (target / "receipt.json").exists():
        return json.loads((target / "receipt.json").read_text())
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    parsed = urlsplit(url)
    parts = parsed.path.strip("/").split("/")
    with tempfile.TemporaryDirectory(dir=cache) as directory:
        parent = Path(directory)
        temp = parent / "snapshot"
        temp.mkdir()
        if parsed.hostname == "github.com":
            info = github_snapshot(parts, temp)
        elif parsed.hostname in {"www.kaggle.com", "kaggle.com"}:
            from kaggle import api
            if parts[0] == "code" and len(parts) >= 3:
                from kagglesdk.kernels.types.kernels_api_service import ApiGetKernelRequest
                req = ApiGetKernelRequest()
                req.user_name, req.kernel_slug = parts[1:3]
                if version:
                    req.version_label = f"v{int(version)}"
                with api.build_kaggle_client() as client:
                    item = client.kernels.kernels_api_client.get_kernel(req)
                if item.metadata.is_private or not item.blob.source:
                    raise ValueError("Expected a public notebook with source")
                blob = item.blob
                if expected_sha and hashlib.sha256(blob.source.encode()).hexdigest() != expected_sha:
                    raise ValueError("Pinned notebook source differs from the recorded digest")
                filename = "source.ipynb" if blob.kernel_type.lower()=="notebook" else "source.txt"
                (temp / filename).write_text(blob.source)
                info = {"kind":"notebook","ref":item.metadata.ref,"id":item.metadata.id, "requested_version":version,
                        "datasets":item.metadata.dataset_data_sources or [],"models":item.metadata.model_data_sources or []}
            else:
                match = re.search(r"/(?:discussion|t)/(\d+)(?:/|$)", parsed.path)
                tid = int(topic_id or (match.group(1) if match else 0))
                if not tid:
                    raise ValueError("Need the numeric public discussion ID")
                topic, comments, _ = api.forums_topic_show(tid, page_size=20)
                if not topic.content or int(topic.id) != tid:
                    raise ValueError("Missing official topic body")
                (temp / "topic.html.txt").write_text(topic.content)
                comments_data = [{"author":getattr(c,"author_name",None),"content":getattr(c,"content","")} for c in comments]
                (temp / "comments.json").write_text(json.dumps(comments_data, ensure_ascii=False))
                info = {"kind":"discussion","topic_id":tid,"author":topic.author_name,"title":topic.title,"official_url":topic.url}
        else:
            raise ValueError("Automatic snapshots support Kaggle and GitHub public sources")
        files = {str(x.relative_to(temp)): hashlib.sha256(x.read_bytes()).hexdigest() for x in temp.rglob("*") if x.is_file()}
        receipt = {"url":url, "retrieved_at":datetime.now(timezone.utc).isoformat(),
                   **info,"sha256":files,"directory":str(target)}
        (temp / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2))
        try:
            temp.rename(target)
        except OSError:
            if not (target / "receipt.json").exists():
                raise
        return receipt


def source_links(items):
    """Primary and code URLs. Supporting citations are not download instructions."""
    urls = {}
    for card in items:
        pin = (card.get("notebook_version"), card.get("source_sha256"))
        urls.setdefault(card["url"], (card.get("topic_id"), *pin))
        code = card.get("public_code")
        if isinstance(code, str) and code.startswith("https://") and code != card["url"]:
            urls.setdefault(code, (None, *pin) if card["url"].startswith(code.rstrip("/") + "/") else (None, None, None))
    return urls


def source_targets(items, urls=None):
    links = source_links(items)
    if urls is not None:
        # Keep known topic IDs, notebook versions and hashes even on targeted sync.
        return {u: links.get(u, (None, None, None)) for u in urls}
    return {u: pin for u, pin in links.items() if not manual_writeup(u, pin[0])}


def sync(items, cache, workers=4, urls=None):
    targets = source_targets(items, urls)

    def fetch(entry):
        url, (tid, version, expected_sha) = entry
        for attempt in range(3):
            try:
                return {"url":url, "ok":True, "directory":snapshot(url, tid, cache, version, expected_sha)["directory"]}
            except ModuleNotFoundError as exc:
                reason = f"Missing optional dependency {exc.name}. See references/solution-library.md."
                break
            except Exception as exc:
                reason = type(exc).__name__
                if isinstance(exc, ValueError):
                    reason = str(exc)[:120]
                    break
                time.sleep(attempt+1)
        return {"url":url, "ok":False, "error":reason}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(fetch, targets.items()))


def discover(terms, limit):
    import yaml
    archive = yaml.safe_load((LIBRARY / "discovery" / "competitions.yml").read_text())["competitions"]
    results = []
    for comp in archive:
        label = " ".join(str(comp.get(k, "")) for k in ("title", "desc", "metric", "link")).casefold()
        if not all(t.casefold() in label for t in terms):
            continue
        results.append({k: comp.get(k) for k in ("title", "link", "metric", "solutions")})
        if len(results) >= limit:
            break
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    stats = sub.add_parser("stats")
    stats.add_argument("--cache", type=Path, default=CACHE)
    stats.add_argument("--verify", action="store_true", help="verify saved SHA-256 digests for all evidence-card sources")
    finder = sub.add_parser("search")
    finder.add_argument("terms", nargs="*")
    finder.add_argument("--limit", type=int, default=8)
    archive = sub.add_parser("discover")
    archive.add_argument("terms", nargs="+")
    archive.add_argument("--limit", type=int, default=5)
    syncer = sub.add_parser("sync")
    syncer.add_argument("--cache", type=Path, default=CACHE)
    syncer.add_argument("--url", action="append", help="sync one source, repeat as needed. Unnumbered writeups require manual reading")
    syncer.add_argument("--workers", type=int, default=4, choices=range(1,9))
    args = parser.parse_args()
    if args.action == "stats":
        cards = records()
        ranked = [r for r in cards if type(r.get("placement")) is int and r["placement"] > 0]
        result = {"records":len(cards), "competitions":len({r["competition"].casefold() for r in cards}),
                  "kinds":dict(Counter(r["kind"] for r in cards)), "ranked":len(ranked),
                  "ranked_solutions":sum(r["kind"] == "solution" for r in ranked)}
        links = source_links(cards)
        targets = source_targets(cards)
        verified = 0
        present = 0
        for url, (_, version, expected_sha) in targets.items():
            key = source_key(f"{url}#version={version}" if version else url)
            folder = args.cache.expanduser() / key
            receipt = folder / "receipt.json"
            if not receipt.exists():
                continue
            present += 1
            if not args.verify:
                continue
            item = json.loads(receipt.read_text())
            files = item["sha256"]
            if not files or item.get("url") != url or expected_sha and expected_sha not in files.values():
                continue
            if all((folder / name).is_file() and hashlib.sha256((folder / name).read_bytes()).hexdigest() == digest
                   for name, digest in files.items()):
                verified += 1
        result.update(source_urls=len(links), syncable_source_urls=len(targets),
                      manual_source_urls=len(links) - len(targets), cached_source_urls=present)
        if args.verify:
            result["verified_source_urls"] = verified
    elif args.action == "discover":
        result = discover(args.terms, args.limit)
    elif args.action == "search":
        result = search(args.terms, args.limit)
    else:
        result = sync(records(), args.cache.expanduser().resolve(), args.workers, urls=args.url)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
