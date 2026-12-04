"""GitHub REST access for Heirloom — stdlib urllib only.

Token discovery order: ``GITHUB_TOKEN``, then ``GH_TOKEN``, then ``gh auth token``
(subprocess fallback). The token is never printed, logged, or included in any
error message or report.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from . import __version__

BASE_URL = "https://api.github.com"
PER_PAGE = 100
_TIMEOUT = 30  # seconds per HTTP request


class HeirloomError(Exception):
    """A fetch failed; the message is user-actionable."""


class RateLimitError(HeirloomError):
    """The GitHub API rate limit was exhausted."""


def get_token() -> str | None:
    """Resolve a GitHub token: GITHUB_TOKEN -> GH_TOKEN -> `gh auth token`."""
    for var in ("GITHUB_TOKEN", "GH_TOKEN"):
        value = os.environ.get(var)
        if value and value.strip():
            return value.strip()
    try:
        proc = subprocess.run(
            ["gh", "auth", "token"], capture_output=True, timeout=15, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode == 0:
        token = proc.stdout.decode("utf-8", "replace").strip()
        if token:
            return token
    return None


def _decode(body: bytes):
    if not body:
        return None
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except json.JSONDecodeError as err:
        raise HeirloomError(f"invalid JSON from the GitHub API: {err}") from err


def _snippet(body: bytes, limit: int = 300) -> str:
    text = body.decode("utf-8", "replace").replace("\n", " ").strip()
    return text[:limit]


def _safe_int(value, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _safe_float(value, default: float):
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def _dedupe(repos: list) -> list:
    seen: dict = {}
    for repo in repos:
        if isinstance(repo, dict) and repo.get("id") is not None:
            seen[repo["id"]] = repo
    return sorted(seen.values(), key=lambda r: (r.get("name") or "").lower())


class GitHubClient:
    """Tiny paginated GitHub REST client (stdlib urllib, read-only GETs)."""

    def __init__(self, token: str | None = None):
        self.token = token
        self.notes: list[str] = []  # estate-level degradation notes for the report
        self._abort = threading.Event()  # set once the rate limit is exhausted

    # -- low-level -----------------------------------------------------------

    def _headers(self) -> dict:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": f"heirloom/{__version__}",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _request(self, path: str, params: dict | None):
        url = BASE_URL + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers=self._headers(), method="GET")
        try:
            with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as err:
            return err.code, {k.lower(): v for k, v in err.headers.items()}, err.read()
        except urllib.error.URLError as err:
            raise HeirloomError(
                f"network error talking to api.github.com: {err.reason}"
            ) from err

    def _get(self, path: str, params: dict | None = None, *, allow_404: bool = False, allow_409: bool = False):
        """GET and decode JSON; tolerant status handling with a clear error path."""
        if self._abort.is_set():
            raise HeirloomError(
                "skipped: the GitHub rate limit was already exhausted earlier in this run"
            )
        retried = False
        while True:
            status, headers, body = self._request(path, params)
            if status == 200:
                return _decode(body)
            if status == 404 and allow_404:
                return None
            if status == 409 and allow_409:
                return None  # e.g. "Git Repository is empty"
            if status in (403, 429):
                if headers.get("x-ratelimit-remaining") == "0":
                    self._abort.set()
                    reset = _safe_int(headers.get("x-ratelimit-reset"), 0)
                    when = (
                        datetime.fromtimestamp(reset, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
                        if reset
                        else "unknown"
                    )
                    raise RateLimitError(
                        "GitHub API rate limit exhausted (resets "
                        + when
                        + "). Provide a token via GITHUB_TOKEN / GH_TOKEN / `gh auth token`, or re-run later."
                    )
                if not retried and (headers.get("retry-after") or b"secondary rate limit" in body.lower()):
                    wait = min(_safe_float(headers.get("retry-after"), 30.0) or 30.0, 60.0)
                    time.sleep(wait)
                    retried = True
                    continue
                raise HeirloomError(f"GitHub API 403 for {path}: {_snippet(body)}")
            if status == 401:
                raise HeirloomError(
                    "GitHub rejected the token (HTTP 401) — check GITHUB_TOKEN / GH_TOKEN / "
                    "`gh auth token`; the token may be expired, revoked or malformed."
                )
            if status >= 500 and not retried:
                time.sleep(2)
                retried = True
                continue
            raise HeirloomError(f"GitHub API {status} for {path}: {_snippet(body)}")

    def paginate(self, path: str, params: dict | None = None, max_pages: int = 50) -> list:
        """Walk every page of a list endpoint (per_page=100)."""
        out: list = []
        params = dict(params or {})
        params.setdefault("per_page", PER_PAGE)
        for page in range(1, max_pages + 1):
            params["page"] = page
            batch = self._get(path, params)
            if not batch:
                break
            if not isinstance(batch, list):
                raise HeirloomError(f"expected a list from {path}, got {type(batch).__name__}")
            out.extend(batch)
            if len(batch) < PER_PAGE:
                break
        return out

    # -- domain calls --------------------------------------------------------

    def whoami(self) -> str | None:
        """Login of the token's identity, or None when the token has no user identity."""
        if not self.token:
            return None
        try:
            data = self._get("/user")
        except HeirloomError:
            return None  # e.g. a repo-scoped Actions installation token
        return (data or {}).get("login")

    def list_repos(self, owner: str, include_private: bool = False):
        """List the owner's repositories; returns (repos, token_mode)."""
        if not self.token:
            repos = self.paginate(f"/users/{owner}/repos", {"type": "owner", "sort": "full_name"})
            mode = "unauthenticated (public repos only — no token found)"
            return _dedupe(repos), mode

        me = self.whoami()
        if me and me.lower() == owner.lower():
            repos = self.paginate(
                "/user/repos",
                {"visibility": "all", "affiliation": "owner", "sort": "full_name"},
            )
            mode = f"authenticated as {me} — full estate, private repos included"
            return _dedupe(repos), mode

        repos = self.paginate(f"/users/{owner}/repos", {"type": "owner", "sort": "full_name"})
        if me is None:
            mode = "token present but no user identity (repo-scoped Actions token?) — public repos only"
        else:
            mode = f"authenticated as {me} — public repos only (owner {owner} is a different account)"
        if include_private and me:
            visible = self.paginate("/user/repos", {"visibility": "all", "sort": "full_name"})
            known = {r.get("id") for r in repos}
            extra = [
                r
                for r in visible
                if (r.get("owner") or {}).get("login", "").lower() == owner.lower()
                and r.get("id") not in known
            ]
            if extra:
                repos.extend(extra)
                mode += f"; added {len(extra)} private repos of {owner} visible to this token via collaboration"
        return _dedupe(repos), mode

    def branch_head(self, full_name: str, branch: str):
        """(HEAD commit sha, tree sha) of a repo's default branch, or (None, None)."""
        data = self._get(
            f"/repos/{full_name}/branches/{urllib.parse.quote(branch)}",
            allow_404=True,
            allow_409=True,
        )
        if not data:
            return None, None
        commit = data.get("commit") or {}
        sha = commit.get("sha")
        tree = ((commit.get("commit") or {}).get("tree") or {}).get("sha")
        return sha, tree

    def has_readme(self, full_name: str) -> bool:
        return self._get(f"/repos/{full_name}/readme", allow_404=True, allow_409=True) is not None

    def has_ci(self, full_name: str) -> bool:
        data = self._get(
            f"/repos/{full_name}/contents/.github/workflows", allow_404=True, allow_409=True
        )
        return bool(isinstance(data, list) and data)

    def commits_since(self, full_name: str, since_iso: str, max_pages: int = 3) -> int:
        """Commit count since a date (capped at max_pages * 100 = 300)."""
        total = 0
        params: dict = {"since": since_iso, "per_page": PER_PAGE}
        for page in range(1, max_pages + 1):
            params["page"] = page
            batch = self._get(
                f"/repos/{full_name}/commits", params, allow_404=True, allow_409=True
            )
            if not isinstance(batch, list) or not batch:
                break
            total += len(batch)
            if len(batch) < PER_PAGE:
                break
        return total

    # -- enrichment ----------------------------------------------------------

    def enrich(self, repos: list, now: datetime | None = None, workers: int = 8) -> None:
        """Fetch per-repo enrichment (branch head SHAs, README, CI, recent commits).

        Mutates repo dicts in place, adding ``heirloom_*`` keys. Tolerant of
        failures: each failure is recorded in the repo's notes and safe defaults
        are used. On a hard rate limit the remaining reads are skipped and an
        estate-level note is recorded (tree-SHA clustering degrades gracefully).
        """
        now = now or datetime.now(timezone.utc)
        since = (now - timedelta(days=90)).strftime("%Y-%m-%dT%H:%M:%SZ")

        def one(repo: dict) -> None:
            if self._abort.is_set():
                repo["heirloom_notes"] = ["skipped: enrichment aborted after rate limit"]
                return
            full = repo.get("full_name") or repo.get("name") or ""
            notes: list[str] = []
            branch = repo.get("default_branch")
            if branch:
                try:
                    sha, tree = self.branch_head(full, branch)
                    repo["heirloom_head_sha"] = sha
                    repo["heirloom_tree_sha"] = tree
                except HeirloomError as err:
                    repo["heirloom_head_sha"] = None
                    repo["heirloom_tree_sha"] = None
                    notes.append(f"branch head: {err}")
            else:
                repo["heirloom_head_sha"] = None
                repo["heirloom_tree_sha"] = None
                notes.append("no default branch (empty repository)")
            for key, fn in (
                ("heirloom_has_readme", self.has_readme),
                ("heirloom_has_ci", self.has_ci),
            ):
                try:
                    repo[key] = fn(full)
                except HeirloomError as err:
                    repo[key] = None  # unknown — never treated as verified-absent
                    notes.append(f"{key}: {err}")
            try:
                repo["heirloom_commits_90d"] = self.commits_since(full, since)
            except HeirloomError as err:
                repo["heirloom_commits_90d"] = 0
                notes.append(f"commits: {err}")
            repo["heirloom_notes"] = notes

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(one, repo) for repo in repos]
            for fut in futures:
                try:
                    fut.result()
                except RateLimitError as err:  # defensive: workers catch these per call
                    self._abort.set()
                    self.notes.append(f"enrichment aborted after rate limit: {err}")
                except Exception as err:  # never let one repo kill the audit
                    self.notes.append(f"enrichment worker error: {err}")

        if self._abort.is_set():
            self.notes.append(
                "tree-SHA/README/CI reads incomplete: GitHub rate limit hit during enrichment — "
                "clustering fell back to name signals for the remaining repos"
            )
        for repo in repos:
            repo.setdefault("heirloom_head_sha", None)
            repo.setdefault("heirloom_tree_sha", None)
            repo.setdefault("heirloom_has_readme", None)
            repo.setdefault("heirloom_has_ci", None)
            repo.setdefault("heirloom_commits_90d", 0)
            repo.setdefault("heirloom_notes", [])
