# righthand: role=hub
"""Read-only GitHub tools, via the gh CLI and the account named in ~/.config/righthand/config.json.

Only fixed, read-only gh subcommands are run (search, view, list, GET api). Nothing here can comment, merge,
close or push.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from core import NotConfigured, config, log, tool

GH = shutil.which("gh") or "/opt/homebrew/bin/gh"


def _account() -> str:
    """The GitHub account to read: "github_account" in config.json, else whoever `gh` is signed in as."""
    acct = str(config().get("github_account") or "").strip()
    if acct or not Path(GH).exists():
        return acct
    try:
        return subprocess.run([GH, "api", "user", "-q", ".login"], capture_output=True, text=True, timeout=15).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


# Being signed in to `gh` is not a yes to Righthand reading his repositories (private ones too) every few minutes:
# that is said in Settings > Connections ("github_enabled"). Set up before that switch existed: an account named.
if not config().get("github_enabled", bool(config().get("github_account"))):
    raise NotConfigured("GitHub is off: turn it on in Settings > Connections")
ACCOUNT = _account()
if not ACCOUNT or not Path(GH).exists():
    raise NotConfigured("install the GitHub command line (gh) and run `gh auth login` to let Righthand read your GitHub work")
REPO_RE = re.compile(r"^[\w.-]+/[\w.-]+$")
_cache: dict = {}

# Everything the owner has open is fetched ahead of time and kept fresh, so nothing has to be looked up mid-meeting.
STORE_FILE = Path.home() / "Library" / "Caches" / "righthand" / "github.json"
REFRESH_S = 600        # background refresh interval
FRESH_S = 900          # a stored item younger than this is served without touching GitHub
RECHECK_S = 1800       # unchanged items are still re-fetched this often (CI results do not bump updatedAt)
_store: dict = {"at": 0, "work": "", "order": [], "items": {}}  # items: key -> {at, updated, text, digest}
_store_lock = threading.Lock()
_refresh_lock = threading.Lock()


def _env() -> dict:
    """gh may be logged in to several accounts; always act as the configured one."""
    acct = ACCOUNT
    tok = _cache.get(("token", acct))
    if not tok:
        tok = subprocess.run([GH, "auth", "token", "--user", acct], capture_output=True, text=True, timeout=20).stdout.strip()
        if not tok:
            raise RuntimeError(f"gh is not logged in as {acct} (run: gh auth login)")
        _cache[("token", acct)] = tok
    return {**os.environ, "GH_TOKEN": tok, "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"}


def gh(*args: str, timeout: int = 40):
    p = subprocess.run([GH, *args], capture_output=True, text=True, timeout=timeout, env=_env())
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout).strip()[:400])
    return p.stdout


def ghj(*args: str):
    return json.loads(gh(*args) or "null")


def owners() -> list[str]:
    """The account plus its organisations: the scope for searches without a repo."""
    if "owners" not in _cache:
        orgs = [o["login"] for o in ghj("api", "user/orgs")]
        _cache["owners"] = [ACCOUNT, *orgs]
    return _cache["owners"]


def _repo(repo: str) -> str:
    repo = (repo or "").strip().removeprefix("https://github.com/").strip("/")
    if "/" not in repo and repo:  # bare name: try the user's own account, then orgs
        for o in owners():
            try:
                gh("api", f"repos/{o}/{repo}", "-q", ".id")
                return f"{o}/{repo}"
            except RuntimeError:
                continue
    if not REPO_RE.match(repo):
        import difflib
        known = list(_repos.get("order") or []) if "_repos" in globals() else []
        near = difflib.get_close_matches(repo.lower(), [k.split("/")[-1].lower() for k in known], n=3, cutoff=0.5)
        names = [k for k in known if k.split("/")[-1].lower() in near]
        raise ValueError(f"no repository called {repo!r} among his" + (f"; nearest: {', '.join(names)}" if names else
                         "; github_repos lists them (or give it as owner/name)"))
    return repo


def _day(ts: str | None) -> str:
    return (ts or "")[:10]


def _line(i: dict) -> str:
    repo = (i.get("repository") or {}).get("nameWithOwner", "")
    flags = " [draft]" if i.get("isDraft") else ""
    state = i.get("state", "")
    state = f" ({state.lower()})" if state and state.lower() != "open" else ""
    return f"- {repo}#{i['number']} {i['title']}{flags}{state} · updated {_day(i.get('updatedAt'))}"


SEARCH_FIELDS = "repository,number,title,updatedAt,state,url"


def _work() -> list[tuple[str, list[dict]]]:
    with ThreadPoolExecutor(3) as pool:
        mine = pool.submit(ghj, "search", "prs", "--author=@me", "--state=open", "--json", SEARCH_FIELDS + ",isDraft", "--limit", "20")
        review = pool.submit(ghj, "search", "prs", "--review-requested=@me", "--state=open", "--json", SEARCH_FIELDS + ",isDraft", "--limit", "20")
        issues = pool.submit(ghj, "search", "issues", "--assignee=@me", "--state=open", "--json", SEARCH_FIELDS, "--limit", "20")
    newest = lambda items: sorted(items, key=lambda i: i.get("updatedAt", ""), reverse=True)  # noqa: E731
    return [("My open pull requests", newest(mine.result())), ("Waiting for my review", newest(review.result())),
            ("Issues assigned to me", newest(issues.result()))]


def _work_text(groups: list[tuple[str, list[dict]]]) -> str:
    out = []
    for title, items in groups:
        out.append(f"{title} ({len(items)}):")
        out += [_line(i) for i in items] or ["- none"]
    return "\n".join(out)


def refresh() -> bool:
    """Re-read his open work and the details of every item. Returns True when anything changed."""
    with _refresh_lock:
        t0 = time.time()
        groups = _work()
        todo, order = [], []
        with _store_lock:
            old = dict(_store["items"])
        for title, items in groups:
            for i in items:
                repo = i["repository"]["nameWithOwner"]
                key = f"{repo}#{i['number']}".lower()
                order.append((title, key, _line(i)))
                hit = old.get(key)
                if not hit or hit.get("updated") != i.get("updatedAt") or time.time() - hit["at"] > RECHECK_S:
                    todo.append((key, repo, i["number"]))
        fetched: dict = {}
        if todo:
            def one(t):
                try:
                    return t[0], _fetch_item(t[1], t[2])
                except Exception as e:  # noqa: BLE001
                    log(f"github: could not fetch {t[0]}: {e}")
                    return t[0], None
            with ThreadPoolExecutor(6) as pool:
                fetched = {k: v for k, v in pool.map(one, todo) if v}
        work = _work_text(groups)
        with _store_lock:
            before = digest_text()
            _store["items"].update(fetched)
            keep = {k for _, k, _ in order}
            for k in [k for k, v in _store["items"].items() if k not in keep and time.time() - v["at"] > 86400]:
                del _store["items"][k]
            _store.update(at=time.time(), work=work, order=order)
            changed = digest_text() != before
            try:
                STORE_FILE.parent.mkdir(parents=True, exist_ok=True)
                STORE_FILE.write_text(json.dumps(_store))
            except OSError as e:
                log(f"github: cache not saved: {e}")
        log(f"github: refreshed {len(order)} items ({len(fetched)} fetched) in {time.time() - t0:.1f}s")
        return changed


def digest_text() -> str:
    """his open work with a status line per item, built from the store (no network). Caller holds no lock needed for reads."""
    out, last = [], None
    for title, key, line in _store["order"]:
        if title != last:
            out.append(f"{title}:")
            last = title
        out.append(line.split(" · updated")[0])
        item = _store["items"].get(key)
        if item:
            out.append(item["digest"])
    return "\n".join(out)


def _background() -> None:
    try:
        loaded = json.loads(STORE_FILE.read_text())
        if isinstance(loaded.get("items"), dict):
            _store.update(loaded)
            _store["order"] = [tuple(o) for o in _store.get("order", [])]
    except (OSError, ValueError):
        pass
    while True:
        try:
            if time.time() - _store["at"] > REFRESH_S - 5:
                refresh()
        except Exception as e:  # noqa: BLE001
            log(f"github: background refresh failed: {e}")
        time.sleep(REFRESH_S if time.time() - _store["at"] < REFRESH_S else 60)


threading.Thread(target=_background, daemon=True).start()


@tool(group="github", description=(
    "his current GitHub work: his open pull requests, pull requests waiting for his review, and open issues "
    "assigned to him, each with its status (CI, reviews, mergeable) and a one-line description. Use for 'what am "
    "I working on', 'what's waiting on me', or a pre-meeting brief."))
def github_my_work() -> str:
    if not _store["order"] or time.time() - _store["at"] > FRESH_S:
        refresh()
    return digest_text() or "Nothing open."


@tool(group="internal", description="Refresh the GitHub store now. Returns 'changed' or 'unchanged'.")
def github_refresh() -> str:
    return "changed" if refresh() else "unchanged"


@tool(group="github", description=(
    "Search issues or pull requests in his repositories and organisations by keywords (e.g. 'login bug', "
    "'printing'). Returns matching items with repo, number, title and state. Follow up with github_view for details."),
    params={"query": {"type": "string", "description": "Keywords to search for"},
            "kind": {"type": "string", "enum": ["issues", "prs"], "description": "What to search; default issues"},
            "repo": {"type": "string", "description": "Optional owner/name to limit the search to one repository"},
            "state": {"type": "string", "enum": ["open", "closed", "all"], "description": "Default all"}},
    required=["query"])
def github_search(query: str, kind: str = "issues", repo: str = "", state: str = "all") -> str:
    kind = "prs" if kind == "prs" else "issues"
    args = ["search", kind, *query.split(), "--json", SEARCH_FIELDS, "--limit", "12"]
    if state in ("open", "closed"):
        args += ["--state", state]
    if repo:
        args += ["--repo", _repo(repo)]
    else:
        for o in owners():
            args += ["--owner", o]
    items = ghj(*args)
    if not items and kind == "issues":  # people say "issue" for PRs too
        items = ghj(*["prs" if a == "issues" else a for a in args])
    return "\n".join(_line(i) for i in items) or "No matches."


def _clip(s: str | None, n: int) -> str:
    s = re.sub(r"<!--.*?-->", "", s or "", flags=re.S).strip()
    return s if len(s) <= n else s[:n] + " …"


@tool(group="github", description=(
    "Read one issue or pull request: state, author, labels, description, latest comments, and for pull requests "
    "the review decision, CI check results, mergeability and size."),
    params={"repo": {"type": "string", "description": "owner/name, or just the repo name"},
            "number": {"type": "integer", "description": "Issue or pull request number"}},
    required=["repo", "number"])
def github_view(repo: str, number: int) -> str:
    repo, number = _repo(repo), int(number)
    key = f"{repo}#{number}".lower()
    with _store_lock:
        hit = _store["items"].get(key)
    if hit and time.time() - hit["at"] < FRESH_S:
        return hit["text"]
    item = _fetch_item(repo, number)
    with _store_lock:
        _store["items"][key] = item
    return item["text"]


def _fetch_item(repo: str, number: int) -> dict:
    """Fetch one issue or pull request. Returns {at, updated, text (full), digest (two-line status)}."""
    # Ask for it as a pull request and as an issue at the same time; only one of the two exists.
    pr_fields = ("title,state,isDraft,author,labels,assignees,body,comments,createdAt,updatedAt,url,mergeable,"
                 "reviewDecision,statusCheckRollup,additions,deletions,changedFiles,headRefName,baseRefName,latestReviews,files")
    issue_fields = "title,state,author,labels,assignees,body,comments,createdAt,updatedAt,url"
    with ThreadPoolExecutor(2) as pool:
        f_pr = pool.submit(ghj, "pr", "view", str(number), "--repo", repo, "--json", pr_fields)
        f_issue = pool.submit(ghj, "issue", "view", str(number), "--repo", repo, "--json", issue_fields)
    try:
        i, is_pr = f_pr.result(), True
    except RuntimeError:
        i, is_pr = f_issue.result(), False
    if not is_pr:
        head = [f"Issue {repo}#{number}: {i['title']}", f"State: {i['state'].lower()} · by {i['author']['login']} · "
                f"opened {_day(i['createdAt'])} · updated {_day(i['updatedAt'])}"]
        status = f"issue, {i['state'].lower()}, opened {_day(i['createdAt'])}"
    else:
        checks = i.get("statusCheckRollup") or []
        concl = [(c.get("conclusion") or c.get("state") or c.get("status") or "").upper() for c in checks]
        failed = [c.get("name") or c.get("context") or "?" for c, k in zip(checks, concl) if k in ("FAILURE", "ERROR", "TIMED_OUT", "CANCELLED")]
        pending = sum(k in ("", "PENDING", "IN_PROGRESS", "QUEUED", "EXPECTED") for k in concl)
        ci = "no checks" if not checks else (
            f"{len(failed)} failing ({', '.join(failed[:5])})" if failed else f"{pending} still running" if pending else "all passing")
        reviews = ", ".join(f"{r['author']['login']}: {r['state'].lower()}" for r in i.get("latestReviews") or []) or "none yet"
        head = [f"Pull request {repo}#{number}: {i['title']}",
                f"State: {i['state'].lower()}{' (draft)' if i.get('isDraft') else ''} · by {i['author']['login']} · "
                f"opened {_day(i['createdAt'])} · updated {_day(i['updatedAt'])}",
                f"Branch: {i['headRefName']} -> {i['baseRefName']} · +{i['additions']} -{i['deletions']} in {i['changedFiles']} files",
                f"CI: {ci} · Mergeable: {(i.get('mergeable') or 'unknown').lower()} · "
                f"Review decision: {(i.get('reviewDecision') or 'none').lower().replace('_', ' ')} · Reviews: {reviews}"]
        files = sorted(i.get("files") or [], key=lambda f: f.get("additions", 0) + f.get("deletions", 0), reverse=True)
        if files:
            head.append("Files changed (largest first): " + ", ".join(
                f"{f['path']} (+{f.get('additions', 0)} -{f.get('deletions', 0)})" for f in files[:20])
                + (f", and {len(files) - 20} more" if len(files) > 20 else ""))
        status = (f"pull request, {i['state'].lower()}{' draft' if i.get('isDraft') else ''}, CI {ci}, "
                  f"reviews {reviews}, mergeable {(i.get('mergeable') or 'unknown').lower()}, into {i['baseRefName']}")
    labels = ", ".join(l["name"] for l in i.get("labels") or [])
    assignees = ", ".join(a["login"] for a in i.get("assignees") or [])
    if labels or assignees:
        head.append(f"Labels: {labels or 'none'} · Assigned: {assignees or 'nobody'}")
    out = head + [i["url"], "", "Description:", _clip(i.get("body"), 1500) or "(empty)"]
    comments = i.get("comments") or []
    if comments:
        out += ["", f"Latest comments ({len(comments)} total):"]
        out += [f"- {c['author']['login']} on {_day(c.get('createdAt'))}: {_clip(c.get('body'), 400)}" for c in comments[-5:]]
    gist = re.sub(r"\s+", " ", re.sub(r"[#*`>|\[\]]|\(https?://\S+\)", "", _clip(i.get("body"), 600))).strip()[:170]
    last = comments[-1] if comments else None
    digest = f"  {status}" + (f"; last comment {_day(last.get('createdAt'))} by {last['author']['login']}" if last else "")
    if gist:
        digest += f"\n  {gist}"
    return {"at": time.time(), "updated": i.get("updatedAt", ""), "text": "\n".join(out), "digest": digest}


@tool(group="github", description=(
    "Read the code changes of a pull request: the actual diff, optionally only for files whose path contains "
    "`path`. Use for implementation questions: how something was built, what a PR changes, which functions or "
    "endpoints it adds. Call github_view first to see which files changed."),
    params={"repo": {"type": "string", "description": "owner/name, or just the repo name"},
            "number": {"type": "integer", "description": "Pull request number"},
            "path": {"type": "string", "description": "Optional: only files whose path contains this text"}},
    required=["repo", "number"])
def github_pr_diff(repo: str, number: int, path: str = "") -> str:
    repo, number = _repo(repo), int(number)
    key = (repo, number)
    hit = _cache.get(("diff", key))
    if not hit or time.time() - hit[0] > FRESH_S:
        hit = (time.time(), gh("pr", "diff", str(number), "--repo", repo, timeout=60))
        _cache[("diff", key)] = hit
    parts = re.split(r"(?m)^(?=diff --git )", hit[1])
    parts = [p for p in parts if p.strip() and (not path or path.lower() in p.split("\n", 1)[0].lower())]
    if not parts:
        return f"No changed files match {path!r}." if path else "The pull request has no changes."
    # Skip lockfiles and generated files, keep source; show whole small diffs first.
    noisy = re.compile(r"(lock|\.min\.|\.snap|\.svg|\.png|generated|/dist/|\.pbxproj)", re.I)
    parts.sort(key=lambda p: (bool(noisy.search(p.split("\n", 1)[0])), len(p)))
    out, used = [], 0
    for p in parts:
        room = 5600 - used
        if room < 300:
            out.append(f"…{len(parts) - len(out)} more files not shown; pass `path` to read a specific one.")
            break
        chunk = p if len(p) <= room else p[:room] + "\n…(file diff cut)"
        out.append(chunk)
        used += len(chunk)
    return "\n".join(out)


@tool(group="github", description=(
    "Recent activity in one repository: recently updated pull requests and issues, and the latest commits on the "
    "default branch. Use for 'what's new in <repo>' or to prepare for a meeting about a project."),
    params={"repo": {"type": "string", "description": "owner/name, or just the repo name"}}, required=["repo"])
def github_repo_activity(repo: str) -> str:
    repo = _repo(repo)
    prs = ghj("pr", "list", "--repo", repo, "--state", "all", "--limit", "10", "--json", "number,title,state,updatedAt,author,isDraft")
    issues = ghj("issue", "list", "--repo", repo, "--state", "all", "--limit", "10", "--json", "number,title,state,updatedAt,author")
    commits = ghj("api", f"repos/{repo}/commits?per_page=8")
    out = [f"{repo}", "Pull requests (most recently updated):"]
    out += [f"- #{p['number']} {p['title']} ({p['state'].lower()}{', draft' if p.get('isDraft') else ''}) by "
            f"{p['author']['login']} · {_day(p['updatedAt'])}" for p in prs] or ["- none"]
    out.append("Issues (most recently updated):")
    out += [f"- #{i['number']} {i['title']} ({i['state'].lower()}) by {i['author']['login']} · {_day(i['updatedAt'])}"
            for i in issues] or ["- none"]
    out.append("Latest commits:")
    out += [f"- {_day(c['commit']['author']['date'])} {(c.get('author') or {}).get('login') or c['commit']['author']['name']}: "
            f"{c['commit']['message'].splitlines()[0][:100]}" for c in commits or []] or ["- none"]
    return "\n".join(out)


# ---------------------------------------------------------------------------------------------- what the repositories are
# Pull requests and issues say what is being changed; they do not say what a project IS. For each repository he
# pushed to recently, its description, README and the list of its documentation files are fetched ahead of time and
# kept, so "what does X do", "how is X deployed", "where is that documented" are answered from the project's own
# words, in a meeting too, without waiting on GitHub. Read-only, like everything here.
REPOS_FILE = Path.home() / "Library" / "Caches" / "righthand" / "github-repos.json"
REPOS_REFRESH_S = 1800   # how often the list of recent repositories is checked for pushes
REPOS_KEPT = 15
README_KEEP = 9000       # characters of README kept per repository
DOC_NAMES = re.compile(r"(^|/)(README|CONTRIBUTING|ARCHITECTURE|DESIGN|CHANGELOG|ROADMAP|SECURITY|INSTALL|USAGE|CLAUDE|AGENTS|SPEC|NOTES|TODO)[^/]*$", re.I)
DOC_DIRS = re.compile(r"^(docs?|documentation|wiki|guides?|adr|adrs|rfcs?|design|spec|specs)/", re.I)
DOC_EXT = (".md", ".mdx", ".rst", ".txt", ".adoc")
_repos: dict = {"at": 0, "order": [], "items": {}}  # items: "owner/name" -> {pushed, description, about, readme, docs, ...}
_repos_lock = threading.Lock()


def _clean_readme(text: str) -> str:
    """A README as words: without badges, images, HTML and blank runs (they cost the model time and say nothing)."""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)", "", text)   # linked badges
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)                # images
    text = re.sub(r"</?(p|div|img|a|br|picture|source|h\d|span|center|details|summary|table|tr|td|th|kbd|sub|sup)\b[^>]*>", "", text, flags=re.I)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(l.rstrip() for l in text.splitlines())).strip()


def _about(description: str, readme: str) -> str:
    """One line saying what the project is: its description, else the first real sentence of its README."""
    if description:
        return description.strip()
    for para in readme.split("\n\n"):
        para = " ".join(l for l in para.splitlines() if not l.lstrip().startswith(("#", "|", "```", "-", "*", ">"))).strip()
        if len(para) > 30:
            return para[:220]
    return ""


def _fetch_repo(r: dict) -> dict:
    """Everything kept about one repository. `r` is its entry from the GitHub API."""
    import base64
    name, branch = r["full_name"], r.get("default_branch") or "main"
    readme = ""
    try:
        got = ghj("api", f"repos/{name}/readme")
        readme = _clean_readme(base64.b64decode(got.get("content") or "").decode("utf-8", "replace"))
    except (RuntimeError, ValueError):
        pass  # no README
    docs: list[str] = []
    try:
        tree = ghj("api", f"repos/{name}/git/trees/{branch}?recursive=1").get("tree") or []
        paths = [t["path"] for t in tree if t.get("type") == "blob"]
        docs = [p for p in paths if p.lower().endswith(DOC_EXT) and (DOC_DIRS.match(p) or (p.count("/") <= 1 and DOC_NAMES.search(p)))]
        docs = sorted(docs, key=lambda p: (p.count("/"), p.lower()))[:60]
    except (RuntimeError, ValueError, AttributeError):
        pass
    return {"at": time.time(), "pushed": r.get("pushed_at"), "private": bool(r.get("private")), "branch": branch,
            "description": r.get("description") or "", "language": r.get("language") or "",
            "topics": r.get("topics") or [], "homepage": r.get("homepage") or "",
            "open": r.get("open_issues_count", 0), "readme": readme[:README_KEEP], "readme_cut": len(readme) > README_KEEP,
            "docs": docs, "about": _about(r.get("description") or "", readme)}


def refresh_repos() -> int:
    """Check the repositories he pushed to most recently and re-read the ones that changed. Returns how many were read."""
    recent = ghj("api", f"user/repos?sort=pushed&per_page={REPOS_KEPT}") or []
    with _repos_lock:
        old = dict(_repos["items"])
    todo = [r for r in recent if (old.get(r["full_name"]) or {}).get("pushed") != r.get("pushed_at")]

    def one(r):
        try:
            return r["full_name"], _fetch_repo(r)
        except Exception as e:  # noqa: BLE001
            log(f"github: could not read {r['full_name']}: {e}")
            return r["full_name"], None
    with ThreadPoolExecutor(4) as pool:
        fetched = {k: v for k, v in pool.map(one, todo) if v}
    with _repos_lock:
        _repos["items"].update(fetched)
        _repos["order"] = [r["full_name"] for r in recent]
        for k in [k for k in _repos["items"] if k not in _repos["order"] and time.time() - _repos["items"][k]["at"] > 14 * 86400]:
            del _repos["items"][k]
        _repos["at"] = time.time()
        try:
            REPOS_FILE.parent.mkdir(parents=True, exist_ok=True)
            REPOS_FILE.write_text(json.dumps(_repos))
        except OSError as e:
            log(f"github: repositories not saved: {e}")
    if fetched:
        log(f"github: read {len(fetched)} repositories ({', '.join(sorted(fetched))[:160]})")
    return len(fetched)


def _repo_info(repo: str) -> dict:
    """What is kept about a repository; one outside the recent ones is read now and kept too."""
    with _repos_lock:
        hit = _repos["items"].get(repo) or next((v for k, v in _repos["items"].items() if k.lower() == repo.lower()), None)
    if hit:
        return hit
    info = _fetch_repo(ghj("api", f"repos/{repo}"))
    with _repos_lock:
        _repos["items"][repo] = info
    return info


def repos_brief(limit: int = REPOS_KEPT) -> str:
    """One line per recent repository saying what it is (no network)."""
    with _repos_lock:
        rows = [(n, _repos["items"][n]) for n in _repos["order"][:limit] if n in _repos["items"]]
    return "\n".join(f"- {n}{' (private)' if i['private'] else ''}: {_clip(i['about'], 160) or 'no description'}"
                     f" [{i['language'] or 'mixed'}; pushed {_day(i['pushed'])}; {len(i['docs'])} doc files]" for n, i in rows)


def _repos_background() -> None:
    try:
        loaded = json.loads(REPOS_FILE.read_text())
        if isinstance(loaded.get("items"), dict):
            _repos.update(loaded)
    except (OSError, ValueError):
        pass
    while True:
        try:
            if time.time() - _repos["at"] > REPOS_REFRESH_S - 5:
                refresh_repos()
        except Exception as e:  # noqa: BLE001
            log(f"github: reading repositories failed: {e}")
        time.sleep(REPOS_REFRESH_S if time.time() - _repos["at"] < REPOS_REFRESH_S else 120)


threading.Thread(target=_repos_background, daemon=True).start()


@tool(group="github", description=(
    "The repositories he pushed to most recently, each with one line on what the project is, its main language and "
    "how many documentation files it has. Use for 'what projects do I have', or to find a repository's exact name."))
def github_repos() -> str:
    if not _repos["order"]:
        refresh_repos()
    return repos_brief() or "No repositories."


@tool(group="github", description=(
    "What one repository IS, from its own words: description, topics, its README, and the list of its documentation "
    "files (read one with github_file). Use for 'what does <project> do', 'how do I install / run / deploy it', "
    "'how is it built', 'where is that documented', and before a meeting about a project."),
    params={"repo": {"type": "string", "description": "owner/name, or just the repo name"}}, required=["repo"])
def github_repo(repo: str) -> str:
    repo = _repo(repo)
    i = _repo_info(repo)
    out = [f"{repo}{' (private)' if i['private'] else ''}: {i['about'] or 'no description'}",
           f"Language: {i['language'] or 'mixed'} · default branch: {i['branch']} · last push {_day(i['pushed'])} · {i['open']} open issues/PRs"
           + (f" · topics: {', '.join(i['topics'][:8])}" if i["topics"] else "") + (f" · {i['homepage']}" if i["homepage"] else "")]
    if i["docs"]:
        out.append("Documentation files (github_file reads one): " + ", ".join(i["docs"][:40]) + (" …" if len(i["docs"]) > 40 else ""))
    out.append("README:\n" + (i["readme"] + ("\n…(cut; github_file reads the rest)" if i.get("readme_cut") else "") if i["readme"] else "(no README)"))
    return "\n".join(out)


def _top_level(repo: str) -> str:
    try:
        return ", ".join(e["name"] + ("/" if e["type"] == "dir" else "") for e in (ghj("api", f"repos/{repo}/contents") or [])[:40])
    except (RuntimeError, ValueError):
        return ""


def _contents(repo: str, path: str):
    """A folder's entries or a file, with an answer the model can act on when the path is not there."""
    try:
        return ghj("api", f"repos/{repo}/contents/{path}" if path else f"repos/{repo}/contents")
    except RuntimeError as e:
        if "404" in str(e) or "Not Found" in str(e):
            raise RuntimeError(f"no such path {path!r} in {repo}. Its top level has: {_top_level(repo) or '(could not be listed)'}") from None
        raise


@tool(group="github", description=(
    "List the files and folders in a repository, or in one of its folders. Use to find where something lives "
    "before reading it with github_file."),
    params={"repo": {"type": "string", "description": "owner/name, or just the repo name"},
            "path": {"type": "string", "description": "Folder inside the repository; empty for the top level"}},
    required=["repo"])
def github_files(repo: str, path: str = "") -> str:
    repo = _repo(repo)
    path = (path or "").strip().strip("/")
    items = _contents(repo, path)
    if isinstance(items, dict):
        return f"{path} is a file ({items.get('size', 0)} bytes). Read it with github_file."
    rows = sorted(items or [], key=lambda e: (e["type"] != "dir", e["name"].lower()))
    return f"{repo}/{path}".rstrip("/") + ":\n" + ("\n".join(
        f"- {e['name']}/" if e["type"] == "dir" else f"- {e['name']} ({e.get('size', 0)} bytes)" for e in rows[:200]) or "(empty)")


@tool(group="github", description=(
    "Read one file from a repository: a documentation page, a config file or source code. Long files come in parts: "
    "pass `part` 2, 3… to continue. Find paths with github_repo (documentation) or github_files."),
    params={"repo": {"type": "string", "description": "owner/name, or just the repo name"},
            "path": {"type": "string", "description": "Path of the file inside the repository, e.g. docs/deploy.md"},
            "part": {"type": "integer", "description": "Which part of a long file (default 1)"}},
    required=["repo", "path"])
def github_file(repo: str, path: str, part: int = 1) -> str:
    import base64
    repo = _repo(repo)
    path = (path or "").strip().strip("/")
    got = _contents(repo, path)
    if isinstance(got, list):
        return f"{path} is a folder. List it with github_files."
    if got.get("size", 0) > 900_000 or got.get("encoding") != "base64":
        return f"{path} is too large to read here ({got.get('size', 0)} bytes)."
    raw = base64.b64decode(got.get("content") or "")
    if b"\x00" in raw[:2000]:
        return f"{path} is not a text file."
    text = raw.decode("utf-8", "replace")
    if path.lower().endswith((".md", ".mdx")):
        text = _clean_readme(text)
    size, parts = 6000, max(1, -(-len(text) // 6000))
    part = max(1, min(int(part or 1), parts))
    return f"{repo}/{path}" + (f" (part {part} of {parts})" if parts > 1 else "") + ":\n" + text[(part - 1) * size:part * size]


_docs_cache: dict[str, tuple[str, dict[str, str]]] = {}  # repo -> (pushed, {path: text}) of its documentation files


def _docs(repo: str) -> dict[str, str]:
    """The text of a repository's documentation files (README and the files github_repo lists), read once per push."""
    import base64
    info = _repo_info(repo)
    hit = _docs_cache.get(repo)
    if hit and hit[0] == info.get("pushed"):
        return hit[1]
    paths = list(dict.fromkeys(info["docs"]))[:40]

    def one(path: str):
        try:
            got = ghj("api", f"repos/{repo}/contents/{path}")
            if isinstance(got, dict) and got.get("encoding") == "base64" and got.get("size", 0) < 600_000:
                return path, _clean_readme(base64.b64decode(got.get("content") or "").decode("utf-8", "replace"))
        except (RuntimeError, ValueError):
            pass
        return path, ""
    with ThreadPoolExecutor(6) as pool:
        texts = {k: v for k, v in pool.map(one, paths) if v}
    _docs_cache[repo] = (info.get("pushed"), texts)
    return texts


@tool(group="github", description=(
    "Search a repository's documentation (its README and docs files) for words, and get the passages that mention "
    "them with the file each is in. Use for 'where is X documented', 'how does X work in <project>', 'what did we "
    "decide about X'. Works on any of his repositories, private ones too."),
    params={"repo": {"type": "string", "description": "owner/name, or just the repo name"},
            "query": {"type": "string", "description": "Words to look for"}},
    required=["repo", "query"])
def github_docs_search(repo: str, query: str) -> str:
    repo = _repo(repo)
    words = [w for w in re.findall(r"[\w؀-ۿ]+", query.lower()) if len(w) >= 3] or [query.lower().strip()]
    found = []
    for path, text in _docs(repo).items():
        heading = ""
        for para in re.split(r"\n\s*\n", text):
            first = para.lstrip().splitlines()[0] if para.strip() else ""
            if first.startswith("#"):
                heading = first.lstrip("# ").strip()
            low = para.lower()
            hits = sum(1 for w in words if w in low)
            if hits and hits >= max(1, len(words) - 1):  # all the words, or all but one
                at = min((low.find(w) for w in words if w in low), default=0)
                start = para.rfind("\n", 0, at) + 1          # the line the first word is on
                if at - start > 200:                          # a very long line: back to a word boundary
                    start = para.rfind(" ", 0, at - 120) + 1
                found.append((hits, sum(low.count(w) for w in words), path, heading, para[start:start + 600].strip()))
    if not found:
        return f"Nothing about {query!r} in the documentation of {repo} ({len(_docs(repo))} files read). Try other words, or github_code_search for the code."
    found.sort(key=lambda f: (-f[0], -f[1]))
    return "\n\n".join(f"{path}" + (f" (under \"{_clip(heading, 60)}\")" if heading else "") + f":\n{excerpt}"
                       for _, _, path, heading, excerpt in found[:5])


@tool(group="github", description=(
    "Search the code and documentation of his repositories for words (a function name, a setting, an error "
    "message). Returns the files that contain them with the matching lines. Follow up with github_file."),
    params={"query": {"type": "string", "description": "Words to look for"},
            "repo": {"type": "string", "description": "Optional: only in this repository (owner/name or name)"}},
    required=["query"])
def github_code_search(query: str, repo: str = "") -> str:
    scope = ["--repo", _repo(repo)] if repo else [x for o in owners() for x in ("--owner", o)]
    hits = ghj("search", "code", query, *scope, "--limit", "12", "--json", "path,repository,textMatches") or []
    out = []
    for h in hits:
        lines = [l.strip() for m in (h.get("textMatches") or [])[:2] for l in (m.get("fragment") or "").splitlines() if l.strip()][:4]
        out.append(f"- {h['repository']['nameWithOwner']}/{h['path']}" + ("".join(f"\n    {_clip(l, 160)}" for l in lines)))
    if not out and repo:  # GitHub's code search does not index every repository: at least look in its documentation
        return "Nothing found by GitHub's code search (it does not index every repository). In the documentation:\n" + github_docs_search(repo, query)
    if not out:  # across all of them: the READMEs and descriptions kept ready say which projects mention it
        words = [w for w in re.findall(r"[\w\u0600-\u06ff]+", query.lower()) if len(w) >= 3] or [query.lower().strip()]
        with _repos_lock:
            rows = [(n, _repos["items"][n]) for n in _repos["order"] if n in _repos["items"]]
        hits = []
        for name, info in rows:
            text = f"{info['about']}\n{', '.join(info['topics'])}\n{info['readme']}"
            low = text.lower()
            if all(w in low for w in words):
                at = min(low.find(w) for w in words)
                start = text.rfind("\n", 0, at) + 1
                hits.append(f"- {name}: {_clip(text[start:start + 240].strip(), 240)}")
        if hits:
            return ("Nothing found by GitHub's code search (it does not index every repository). These projects mention it in "
                    "their README or description (others may use it without saying so):\n" + "\n".join(hits[:8]))
    return "\n".join(out) or "Nothing found, in the code GitHub has indexed or in the READMEs of his recent repositories."
