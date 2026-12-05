#!/usr/bin/env python3
"""
ar-coursera-dl — Download enrolled Coursera courses for offline study.

Supports:
  • Interactive menu-driven mode (default) — just run the script!
  • Authentication via CAUTH cookie or browser cookies.txt file
  • Listing all enrolled courses and picking one to download
  • Downloading by course name/slug
  • Videos (best quality via yt-dlp), subtitles, readings, supplements, notebooks
  • v2.2: manifest + verification, retry pass, placeholders for quizzes/
    assignments/peer-review (so nothing is silently missing), Range resume
    with size check, empty-folder pruning, yt-dlp via temp cookies file
  • Structured folder layout: Course / Week / Lesson / 01_Video.mp4
  • Resume support (skips already-downloaded files)
  • Progress bars and colored terminal output

Requirements:
  Python 3.10+, requests, yt-dlp, rich (pip install requests yt-dlp rich)

Usage:
  # Interactive mode (recommended)
  python3 coursera-dl.py

  # Or with flags
  coursera-dl --cauth "YOUR_CAUTH" --list
  coursera-dl --cauth "YOUR_CAUTH" --course machine-learning

Author: ar
License: MIT
"""

from __future__ import annotations

import argparse
import getpass
import html
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.cookiejar import MozillaCookieJar
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urljoin

try:
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry
except ImportError:
    print("ERROR: 'requests' is required. Install with: pip install requests")
    sys.exit(1)

try:
    from rich.console import Console
    from rich.progress import (
        BarColumn,
        DownloadColumn,
        Progress,
        SpinnerColumn,
        TaskProgressColumn,
        TextColumn,
        TimeRemainingColumn,
        TransferSpeedColumn,
    )
    from rich.table import Table
    from rich.panel import Panel
    from rich.text import Text
    from rich.markup import escape as rich_escape
    from rich.prompt import Prompt, IntPrompt, Confirm

    HAS_RICH = True
except ImportError:
    HAS_RICH = False

# ─── Constants ────────────────────────────────────────────────────────────────

BASE_URL = "https://www.coursera.org/api"
GRAPHQL_URL = "https://www.coursera.org/graphql"
COURSERA_ORIGIN = "https://www.coursera.org"

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

ITEM_TYPES_OF_INTEREST = {"lecture", "supplement", "notebook", "phasedPeer", "gradedLti"}
# Types Coursera can return that have no direct downloadable file.
# They are NOT skipped silently in v2.2: a small .info.md placeholder is
# saved for each one, so the folder mirrors the real course 1:1.
NON_FILE_TYPES = {
    "quiz", "exam", "assignment", "phasedPeer", "peer", "discussion",
    "ungradedAssignment", "ungradedQuiz", "programmingAssignment",
    "peerReview", "gradedAssignment", "videoQuiz", "practiceQuiz",
    "reflection", "survey", "appItem",
}
DOWNLOADABLE_TYPES = {"lecture", "supplement", "notebook", "gradedLti"}

VERSION = "2.3.0"

# Ensure UTF-8 output on Windows consoles (prevents UnicodeEncodeError on cp1252)
if os.name == "nt":
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

_WIN_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

# ─── Utility helpers ─────────────────────────────────────────────────────────


def sanitize_filename(name: str, max_len: int = 120 if os.name == "nt" else 200) -> str:
    """Remove or replace characters that are invalid in filenames (cross-platform)."""
    if not name:
        return "untitled"
    name = unicodedata.normalize("NFKD", name)
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = re.sub(r"\s+", " ", name).strip()
    # Windows forbids trailing dots and trailing spaces in file/folder names
    name = name.rstrip(". ")
    if len(name) > max_len:
        name = name[:max_len].rstrip(". ")
    if not name:
        return "untitled"
    if os.name == "nt" and name.upper() in _WIN_RESERVED_NAMES:
        name = f"_{name}"
    return name


def clean_path_input(raw: str) -> str:
    """Strip whitespace and surrounding quotes (common when pasting Windows paths)."""
    cleaned = raw.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
        cleaned = cleaned[1:-1].strip()
    return cleaned


def prefix_num(index: int, total: int) -> str:
    """Zero-padded index prefix, e.g. '01' when total < 100."""
    width = max(2, len(str(total)))
    return str(index).zfill(width)


def clear_screen():
    """Clear terminal screen."""
    os.system("cls" if os.name == "nt" else "clear")


def print_banner():
    """Print the app banner."""
    if HAS_RICH:
        Console().print(
            Panel(
                "[bold cyan]coursera-dl[/] v{ver}\n"
                "[dim]Modern Coursera Course Downloader[/]\n"
                "[dim]Download all your enrolled courses from the terminal[/]".format(ver=VERSION),
                expand=False,
                border_style="cyan",
                padding=(1, 3),
            )
        )
    else:
        print()
        print("  ╔════════════════════════════════════════════════╗")
        print(f"  ║   coursera-dl v{VERSION}                          ║")
        print("  ║   Modern Coursera Course Downloader            ║")
        print("  ╚════════════════════════════════════════════════╝")
        print()


def prompt_input(message: str, password: bool = False) -> str:
    """Prompt user for input, optionally hiding input for passwords."""
    if password:
        return getpass.getpass(f"  {message}: ")
    if HAS_RICH:
        return Prompt.ask(f"  {message}")
    return input(f"  {message}: ").strip()


def prompt_choice(message: str, choices: list[str]) -> str:
    """Prompt user to pick from a list of choices."""
    if HAS_RICH:
        return Prompt.ask(f"  {message}", choices=choices)
    while True:
        val = input(f"  {message} [{'/'.join(choices)}]: ").strip()
        if val in choices:
            return val
        print(f"  Invalid choice. Pick one of: {', '.join(choices)}")


def prompt_int(message: str, min_val: int = 1, max_val: int = 999) -> int:
    """Prompt user for an integer in range."""
    while True:
        try:
            if HAS_RICH:
                val = IntPrompt.ask(f"  {message}")
            else:
                val = int(input(f"  {message}: ").strip())
            if min_val <= val <= max_val:
                return val
            print(f"  Please enter a number between {min_val} and {max_val}.")
        except ValueError:
            print("  Please enter a valid number.")


class Logger:
    """Simple logger that uses Rich if available, plain print otherwise."""

    def __init__(self, verbose: bool = False):
        self.verbose = verbose
        self.console = Console(stderr=True) if HAS_RICH else None

    def info(self, msg: str):
        if self.console:
            self.console.print(f"[bold cyan]ℹ[/] {rich_escape(msg)}")
        else:
            print(f"[INFO] {msg}")

    def success(self, msg: str):
        if self.console:
            self.console.print(f"[bold green]✔[/] {rich_escape(msg)}")
        else:
            print(f"[OK]   {msg}")

    def warn(self, msg: str):
        if self.console:
            self.console.print(f"[bold yellow]⚠[/] {rich_escape(msg)}")
        else:
            print(f"[WARN] {msg}")

    def error(self, msg: str):
        if self.console:
            self.console.print(f"[bold red]✖[/] {rich_escape(msg)}")
        else:
            print(f"[ERR]  {msg}", file=sys.stderr)

    def debug(self, msg: str):
        if self.verbose:
            if self.console:
                self.console.print(f"[dim]  → {rich_escape(msg)}[/]")
            else:
                print(f"       → {msg}")


log = Logger()

# ─── Session builder ─────────────────────────────────────────────────────────


def build_session(
    cauth: Optional[str] = None,
    cookies_file: Optional[str] = None,
) -> requests.Session:
    """Build an authenticated requests.Session for Coursera."""

    session = requests.Session()

    # Retry strategy for transient errors
    retry = Retry(
        total=4,
        backoff_factor=1.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "POST", "HEAD"],
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)

    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Origin": COURSERA_ORIGIN,
            "Referer": f"{COURSERA_ORIGIN}/",
        }
    )

    if cookies_file:
        cookie_path = Path(cookies_file)
        if not cookie_path.exists():
            log.error(f"Cookies file not found: {cookies_file}")
            sys.exit(1)

        # Try Netscape format first (cookies.txt)
        jar = MozillaCookieJar()
        try:
            jar.load(str(cookie_path), ignore_discard=True, ignore_expires=True)
            session.cookies.update(jar)
            log.info(f"Loaded {len(jar)} cookies from {cookies_file}")
        except Exception:
            # Try JSON format (Cookie-Editor export)
            try:
                with open(cookie_path, "r", encoding="utf-8") as f:
                    cookie_data = json.load(f)
                if isinstance(cookie_data, list):
                    for c in cookie_data:
                        session.cookies.set(
                            c.get("name", ""),
                            c.get("value", ""),
                            domain=c.get("domain", ".coursera.org"),
                            path=c.get("path", "/"),
                        )
                    log.info(f"Loaded {len(cookie_data)} cookies from JSON file")
                else:
                    raise ValueError("Unexpected JSON structure")
            except Exception as e:
                log.error(f"Could not parse cookies file: {e}")
                sys.exit(1)

    elif cauth:
        session.cookies.set("CAUTH", cauth, domain=".coursera.org", path="/")
    else:
        log.error("No authentication provided. Use --cauth or --cookies.")
        sys.exit(1)

    # Extract CSRF tokens if present and set the header
    csrf3 = session.cookies.get("csrf3_token") or session.cookies.get("csrf_token")
    if csrf3:
        session.headers["X-CSRF3-Token"] = csrf3
        session.headers["X-CSRFToken"] = csrf3

    return session


# ─── API wrappers ─────────────────────────────────────────────────────────────


def api_get(session: requests.Session, path: str, params: dict | None = None) -> Any:
    """Make an authenticated GET to Coursera API."""
    url = f"{BASE_URL}/{path}" if not path.startswith("http") else path
    log.debug(f"GET {url}")
    resp = session.get(url, params=params, timeout=30)
    resp.raise_for_status()
    return resp.json()


def verify_auth(session: requests.Session) -> dict:
    """Verify authentication and return user info."""
    try:
        data = api_get(session, "adminUserPermissions.v1", {"q": "my"})
        elements = data.get("elements", [])
        if not elements:
            raise ValueError("Empty response")
        user_id = elements[0].get("id", "unknown")
        log.success(f"Authenticated as user: {user_id}")
        return {"id": user_id}
    except requests.HTTPError as e:
        # v2.2: adminUserPermissions 403s for some learner accounts even with
        # a valid CAUTH. Fall back to memberships.v1 before declaring failure.
        if e.response is not None and e.response.status_code in (401, 403):
            try:
                data2 = api_get(session, "memberships.v1", {"q": "me", "limit": 1})
                if data2.get("elements") is not None:
                    log.success("Authenticated (verified via enrolments)")
                    return {"id": "unknown"}
            except Exception:
                pass
            log.error(
                "Authentication failed. Your CAUTH cookie may be expired.\n"
                "  → Log into Coursera in your browser\n"
                "  → Open DevTools (F12) → Application → Cookies\n"
                "  → Copy the CAUTH value and try again."
            )
        else:
            log.error(f"Authentication check failed: {e}")
        sys.exit(1)


# ─── Enrolled courses ────────────────────────────────────────────────────────


def get_enrolled_courses(session: requests.Session) -> list[dict]:
    """Fetch all courses the user is enrolled in."""
    courses = []
    start = 0
    limit = 100

    while True:
        try:
            data = api_get(
                session,
                "memberships.v1",
                {
                    "q": "me",
                    "includes": "courseId,course",
                    "fields": "courseId,role,createdAt,course.v1(name,slug,courseType,description)",
                    "start": start,
                    "limit": limit,
                },
            )
        except requests.HTTPError:
            # Fallback to alternative endpoint
            log.debug("Primary memberships endpoint failed, trying alternative...")
            try:
                data = api_get(
                    session,
                    "userCourseMemberships.v1",
                    {
                        "q": "me",
                        "includes": "course",
                        "start": start,
                        "limit": limit,
                    },
                )
            except requests.HTTPError as e:
                log.error(f"Failed to fetch enrolled courses: {e}")
                return courses

        elements = data.get("elements", [])
        linked = data.get("linked", {})
        # v2.2: Coursera returns the key as courses.v1 or course.v1 depending
        # on the endpoint; the old code only checked one and could return
        # courses with empty slug/name.
        _linked_courses: list[dict] = []
        for _k in ("courses.v1", "course.v1", "onDemandCourses.v1"):
            _linked_courses.extend(linked.get(_k, []) or [])
        linked_courses = {c["id"]: c for c in _linked_courses}

        for elem in elements:
            course_id = elem.get("courseId", "")
            course_info = linked_courses.get(course_id, {})
            courses.append(
                {
                    "id": course_id,
                    "slug": course_info.get("slug", ""),
                    "name": course_info.get("name", course_id),
                    "role": elem.get("role", "LEARNER"),
                }
            )

        if len(elements) < limit:
            break
        start += limit

    # Deduplicate by slug
    seen = set()
    unique = []
    for c in courses:
        key = c["slug"] or c["id"]
        if key not in seen:
            seen.add(key)
            unique.append(c)

    return unique


def display_enrolled_courses(courses: list[dict]) -> None:
    """Print enrolled courses as a formatted table."""
    if not courses:
        log.warn("No enrolled courses found.")
        return

    if HAS_RICH:
        console = Console()
        table = Table(
            title=f"📚 Your Enrolled Courses ({len(courses)})",
            show_lines=True,
            title_style="bold white",
        )
        table.add_column("#", style="bold yellow", width=5, justify="center")
        table.add_column("Course Name", style="bold white", min_width=35)
        table.add_column("Slug", style="cyan", min_width=20)
        table.add_column("Role", style="green", width=10)

        for i, c in enumerate(courses, 1):
            table.add_row(str(i), c["name"], c["slug"], c["role"])

        console.print()
        console.print(table)
        console.print()
    else:
        print(f"\n{'═'*70}")
        print(f"  📚 Your Enrolled Courses ({len(courses)})")
        print(f"{'═'*70}")
        for i, c in enumerate(courses, 1):
            print(f"  {i:4}. {c['name']}")
            print(f"        slug: {c['slug']}")
        print(f"{'═'*70}\n")


# ─── Course structure ────────────────────────────────────────────────────────


def get_course_info(session: requests.Session, slug: str) -> dict[str, str]:
    """Resolve a course slug to its internal ID and original Coursera title."""
    try:
        data = api_get(
            session,
            "onDemandCourses.v1",
            {"q": "slug", "slug": slug,
             "fields": "id,name,slug,description,workload,primaryLanguages"},
        )
    except requests.HTTPError:
        data = api_get(session, "onDemandCourses.v1", {"q": "slug", "slug": slug})

    elements = data.get("elements", [])
    if not elements:
        log.error(f"Course not found: {slug}")
        sys.exit(1)

    elem = elements[0]
    return {
        "id": elem["id"],
        "name": elem.get("name") or slug,
        "slug": elem.get("slug") or slug,
        "description": elem.get("description") or "",
        "workload": elem.get("workload") or "",
        "languages": elem.get("primaryLanguages") or [],
    }


def get_course_id(session: requests.Session, slug: str) -> str:
    """Resolve a course slug to its internal ID."""
    return get_course_info(session, slug)["id"]


def get_course_materials(session: requests.Session, course_slug_or_id: str) -> dict:
    """Fetch the full course structure (modules → lessons → items)."""
    params_list = [
        {
            "q": "slug",
            "slug": course_slug_or_id,
            "includes": "modules,lessons,passableItemGroups,passableItemGroupChoices,items,tracks,gradePolicy",
            "fields": (
                "moduleIds,"
                "onDemandCourseMaterialModules.v1(name,slug,description,timeCommitment,lessonIds,optional,learningObjectives),"
                "onDemandCourseMaterialLessons.v1(name,slug,timeCommitment,elementIds,optional,trackId),"
                "onDemandCourseMaterialItems.v2(name,slug,timeCommitment,contentSummary,isLocked,lockableByItem,itemLockedReasonCode,trackId,isRequiredForPassing)"
            ),
            "showLockedItems": "true",
        },
        {
            "q": "slug",
            "slug": course_slug_or_id,
            "includes": "modules,lessons,passableItemGroups,passableItemGroupChoices,items",
            "showLockedItems": "true",
        },
    ]

    last_err = None
    for params in params_list:
        try:
            data = api_get(session, "onDemandCourseMaterials.v2", params)
            linked = data.get("linked", {})
            has_items = any(
                k.startswith("onDemandCourseMaterialItems") and linked.get(k)
                for k in linked
            )
            if has_items or params is params_list[-1]:
                return data
            log.debug("Materials response had no linked items, retrying without field filter...")
        except requests.HTTPError as e:
            last_err = e
            log.debug(f"get_course_materials attempt failed: {e}")

    if last_err:
        raise last_err
    return {}


def get_course_materials_by_id(session: requests.Session, course_id: str) -> dict:
    """Fetch course materials using the course ID directly without strict field filters."""
    return api_get(
        session,
        "onDemandCourseMaterials.v2",
        {
            "q": "id",
            "id": course_id,
            "includes": "modules,lessons,passableItemGroups,passableItemGroupChoices,items",
            "showLockedItems": "true",
        },
    )


def _collect_linked(linked: dict, prefix: str) -> list[dict]:
    """Collect linked objects whose resource key starts with prefix (.v1, .v2, etc.)."""
    collected: list[dict] = []
    for key, val in linked.items():
        if key.startswith(prefix) and isinstance(val, list):
            collected.extend(val)
    return collected


def _index_by_id(records: list[dict]) -> dict[str, dict]:
    """Index Coursera linked records by exact id, raw suffix id, and common prefixes."""
    mapping: dict[str, dict] = {}
    for rec in records:
        rec_id = rec.get("id", "")
        if not rec_id:
            continue
        mapping[rec_id] = rec
        raw_id = rec_id.split("~")[-1]
        if raw_id not in mapping:
            mapping[raw_id] = rec
    return mapping


def parse_course_structure(materials_data: dict) -> list[dict]:
    """Parse the raw API response into a clean hierarchical structure."""
    linked = materials_data.get("linked", {})
    log.debug(f"Linked resource keys: {list(linked.keys())}")

    modules_map = _index_by_id(_collect_linked(linked, "onDemandCourseMaterialModules"))
    lessons_map = _index_by_id(_collect_linked(linked, "onDemandCourseMaterialLessons"))
    items_map = _index_by_id(_collect_linked(linked, "onDemandCourseMaterialItems"))
    groups_map = _index_by_id(_collect_linked(linked, "onDemandCourseMaterialPassableItemGroups"))
    choices_map = _index_by_id(_collect_linked(linked, "onDemandCourseMaterialPassableItemGroupChoices"))

    elements = materials_data.get("elements", [])
    if not elements:
        return []

    module_ids = elements[0].get("moduleIds", [])

    def resolve_item(item_id: str) -> dict:
        return (
            items_map.get(item_id)
            or items_map.get(item_id.split("~")[-1])
            or {}
        )

    def make_item_entry(item_id: str, item: dict, group_name: str = "") -> dict:
        content_summary = item.get("contentSummary") or item.get("content") or {}
        if not isinstance(content_summary, dict):
            content_summary = {}
        item_type = (
            content_summary.get("typeName")
            or item.get("typeName")
            or "unknown"
        )
        return {
            "id": item_id,
            "name": item.get("name", "Unknown Item"),
            "type": item_type,
            "is_locked": item.get("isLocked", False),
            "lock_reason": item.get("itemLockedReasonCode", ""),
            # v2.3: these were fetched by the API and then dropped in v2.1/v2.2.
            "time_commitment": item.get("timeCommitment"),
            "optional": bool(item.get("optional", False)),
            "is_required_for_passing": bool(item.get("isRequiredForPassing", False)),
            "track_id": item.get("trackId") or "",
            "group": group_name,
            "content_summary": content_summary,
        }

    structure = []
    for mod_id in module_ids:
        mod = modules_map.get(mod_id) or modules_map.get(mod_id.split("~")[-1]) or {}
        module_entry = {
            "id": mod_id,
            "name": mod.get("name", "Unknown Module"),
            "description": mod.get("description") or "",
            "time_commitment": mod.get("timeCommitment"),
            "optional": bool(mod.get("optional", False)),
            "learning_objectives": mod.get("learningObjectives") or [],
            "lessons": [],
        }

        for les_id in mod.get("lessonIds", []):
            les = lessons_map.get(les_id) or lessons_map.get(les_id.split("~")[-1]) or {}
            lesson_entry = {
                "id": les_id,
                "name": les.get("name", "Unknown Lesson"),
                "time_commitment": les.get("timeCommitment"),
                "optional": bool(les.get("optional", False)),
                "track_id": les.get("trackId") or "",
                "items": [],
            }

            element_ids = les.get("elementIds") or les.get("itemIds") or []
            for elem_id in element_ids:
                # Handle item groups (e.g. "itemGroup~xyz") if present
                if elem_id.startswith("itemGroup~"):
                    grp = groups_map.get(elem_id) or groups_map.get(elem_id.split("~")[-1]) or {}
                    # v2.3: keep the group name instead of flattening silently —
                    # Coursera shows these as "choose one of..." groups.
                    _gname = grp.get("name") or grp.get("title") or "Choice group"
                    for choice_id in grp.get("choiceIds", []):
                        choice = choices_map.get(choice_id) or choices_map.get(choice_id.split("~")[-1]) or {}
                        for sub_item_id in choice.get("itemIds", []):
                            lesson_entry["items"].append(
                                make_item_entry(sub_item_id, resolve_item(sub_item_id), group_name=_gname)
                            )
                    continue

                lesson_entry["items"].append(
                    make_item_entry(elem_id, resolve_item(elem_id))
                )

            module_entry["lessons"].append(lesson_entry)

        structure.append(module_entry)

    return structure


# ─── Content downloaders ─────────────────────────────────────────────────────


def download_file(
    session: requests.Session,
    url: str,
    dest: Path,
    desc: str = "",
    overwrite: bool = False,
) -> bool:
    """Download a file with resume + size validation. Returns True on success.
    v2.2 fix: the old code treated ANY non-empty file as done, so a truncated
    download was skipped forever. Now we check Content-Length first (HEAD),
    resume with Range when a .part file exists, and verify the final size.
    """
    if url.startswith("/"):
        url = urljoin(COURSERA_ORIGIN, url)
    dest.parent.mkdir(parents=True, exist_ok=True)

    # --- size check: is the existing file already complete? ---
    expected = 0
    if not overwrite and dest.exists() and dest.stat().st_size > 0:
        try:
            head = session.head(url, timeout=30, allow_redirects=True)
            if head.ok:
                expected = int(head.headers.get("content-length", 0))
        except requests.RequestException:
            expected = 0
        if expected and dest.stat().st_size >= expected:
            log.debug(f"Skipping (complete, {expected} bytes): {dest.name}")
            return True
        if expected and dest.stat().st_size < expected:
            log.debug(f"Re-downloading truncated file ({dest.stat().st_size}/{expected}): {dest.name}")
        elif not expected:
            # No Content-Length to verify against: keep old behaviour.
            log.debug(f"Skipping (exists): {dest.name}")
            return True

    tmp_dest = dest.with_suffix(dest.suffix + ".part")
    headers: dict[str, str] = {}
    resume_from = 0
    if tmp_dest.exists() and tmp_dest.stat().st_size > 0:
        resume_from = tmp_dest.stat().st_size
        headers["Range"] = f"bytes={resume_from}-"
        log.debug(f"Resuming {dest.name} from {resume_from} bytes")

    try:
        resp = session.get(url, stream=True, timeout=60, headers=headers)
        resp.raise_for_status()
    except requests.RequestException as e:
        log.warn(f"Download failed ({desc}): {e}")
        return False

    # Server ignored Range (200 instead of 206) -> restart from scratch.
    if resume_from and resp.status_code == 200:
        resume_from = 0
        tmp_dest.unlink(missing_ok=True)

    total = int(resp.headers.get("content-length", 0))
    if total and resume_from:
        total += resume_from
    if not total and expected:
        total = expected

    try:
        if HAS_RICH and total > 0:
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}", justify="left"),
                BarColumn(bar_width=30),
                TaskProgressColumn(),
                DownloadColumn(),
                TransferSpeedColumn(),
                TimeRemainingColumn(),
                console=Console(stderr=True),
                transient=True,
            ) as progress:
                task = progress.add_task(desc[:50] or dest.name, total=total)
                with open(tmp_dest, "ab" if resume_from else "wb") as f:
                    for chunk in resp.iter_content(chunk_size=1024 * 64):
                        f.write(chunk)
                        progress.advance(task, len(chunk))
        else:
            with open(tmp_dest, "ab" if resume_from else "wb") as f:
                downloaded = 0
                for chunk in resp.iter_content(chunk_size=1024 * 64):
                    f.write(chunk)
                    downloaded += len(chunk)

        tmp_dest.replace(dest)
        if expected and dest.stat().st_size < expected:
            log.warn(f"Truncated download ({dest.stat().st_size}/{expected}): {dest.name}")
            return False
        return True

    except Exception as e:
        log.warn(f"Write failed for {dest.name}: {e}")
        if tmp_dest.exists():
            tmp_dest.unlink()
        return False


def resolve_ytdlp_cmd() -> list[str]:
    """Locate yt-dlp executable across PATH, active venv Scripts/bin, or python -m yt_dlp."""
    exe_name = "yt-dlp.exe" if os.name == "nt" else "yt-dlp"
    venv_exe = Path(sys.executable).resolve().parent / exe_name
    if venv_exe.exists():
        return [str(venv_exe)]
    which_exe = shutil.which("yt-dlp")
    if which_exe:
        return [which_exe]
    return [sys.executable, "-m", "yt_dlp"]


def download_video_ytdlp(
    session: requests.Session,
    video_url: str,
    dest: Path,
    subtitles: bool = True,
    overwrite: bool = False,
) -> bool:
    """Use yt-dlp to download a video (handles HLS/DASH/MP4)."""
    if not overwrite and dest.exists() and dest.stat().st_size > 0:
        log.debug(f"Skipping (exists): {dest.name}")
        return True

    if video_url.startswith("/"):
        video_url = urljoin(COURSERA_ORIGIN, video_url)

    dest.parent.mkdir(parents=True, exist_ok=True)

    # v2.2: pass cookies via a temp Netscape file, not --add-header Cookie.
    # The old way put the CAUTH value in the subprocess argv (visible in
    # `ps` / logs) and broke when a cookie value contained ';' or spaces.
    import tempfile
    cookie_file = None
    try:
        fd, cookie_file = tempfile.mkstemp(prefix="coursera_cookies_", suffix=".txt")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("# Netscape HTTP Cookie File\n")
            for c in session.cookies:
                f.write(f".coursera.org\tTRUE\t/\tTRUE\t0\t{c.name}\t{c.value}\n")
    except Exception:
        cookie_file = None

    cmd = [
        *resolve_ytdlp_cmd(),
        "--no-warnings",
        "--no-check-certificates",
        "-f", "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
        "--merge-output-format", "mp4",
        "-o", str(dest),
        "--add-header", f"User-Agent: {USER_AGENT}",
        "--add-header", f"Referer: {COURSERA_ORIGIN}/",
    ]
    if cookie_file:
        cmd += ["--cookies", cookie_file]
    cmd += [
        "--retries", "5",
        "--fragment-retries", "5",
        "--concurrent-fragments", "4",
        "--force-overwrites" if overwrite else "--no-overwrites",
    ]

    if subtitles:
        cmd.extend([
            "--write-subs",
            "--sub-langs", "en.*,en",
            "--convert-subs", "srt",
        ])

    cmd.append(video_url)

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=600,
        )
        if cookie_file:
            try:
                os.unlink(cookie_file)
            except OSError:
                pass
        if result.returncode == 0:
            # yt-dlp may leave a 0-byte file on failure; treat that as failure.
            if dest.exists() and dest.stat().st_size == 0:
                dest.unlink()
                return False
            return True
        else:
            log.debug(f"yt-dlp stderr: {result.stderr[:300]}")
            return False
    except FileNotFoundError:
        if cookie_file:
            try: os.unlink(cookie_file)
            except OSError: pass
        log.warn("yt-dlp not found. Install with: pip install yt-dlp")
        return False
    except subprocess.TimeoutExpired:
        if cookie_file:
            try: os.unlink(cookie_file)
            except OSError: pass
        log.warn(f"yt-dlp timed out for {dest.name}")
        return False


def _extract_url_from_source(source_entry: Any) -> str | None:
    """Extract a video URL from a Coursera resolution source dict/list/str."""
    if isinstance(source_entry, list) and source_entry:
        for item in source_entry:
            url = _extract_url_from_source(item)
            if url:
                return url
    elif isinstance(source_entry, dict):
        return (
            source_entry.get("mp4VideoUrl")
            or source_entry.get("webMVideoUrl")
            or source_entry.get("url")
        )
    elif isinstance(source_entry, str) and source_entry.startswith(("http", "/")):
        return source_entry
    return None


def get_video_info(
    session: requests.Session, course_id: str, item_id: str
) -> dict | None:
    """Fetch video stream URLs and subtitles for a lecture item."""
    raw_item_id = item_id.split("~")[-1] if "~" in item_id else item_id

    data = None
    endpoints = [
        (
            f"onDemandLectureVideos.v1/{course_id}~{raw_item_id}",
            {"includes": "video", "fields": "onDemandVideos.v1(sources,subtitles,subtitlesVtt,subtitlesTxt)"},
        ),
        (
            f"onDemandLectureVideos.v1/{course_id}~{raw_item_id}",
            {"includes": "video"},
        ),
        (
            f"onDemandVideos.v1/{course_id}~{raw_item_id}",
            {"fields": "sources,subtitles,subtitlesVtt,subtitlesTxt"},
        ),
    ]

    last_err = None
    for path, params in endpoints:
        try:
            data = api_get(session, path, params)
            break
        except requests.HTTPError as e:
            last_err = e
            log.debug(f"Video API fallback ({path}): {e}")

    if data is None:
        if last_err is not None and last_err.response is not None:
            status = last_err.response.status_code
            if status in (401, 403):
                log.warn(f"Access denied ({status}) fetching video for item {raw_item_id}")
            else:
                log.debug(f"Video API failed ({status}) for item {raw_item_id}")
        return None

    linked = data.get("linked", {})
    videos = linked.get("onDemandVideos.v1", [])
    elements = data.get("elements", [])

    # If onDemandLectureVideos returned elements with videoId but no linked video, fetch it
    if not videos and elements and isinstance(elements[0], dict):
        video_id = elements[0].get("videoId")
        if video_id and "sources" not in elements[0]:
            try:
                vdata = api_get(
                    session,
                    f"onDemandVideos.v1/{video_id}",
                    {"fields": "sources,subtitles,subtitlesVtt,subtitlesTxt"},
                )
                videos = vdata.get("elements", [])
            except requests.HTTPError as e:
                log.debug(f"onDemandVideos.v1/{video_id} failed: {e}")

    video_data = None
    if videos:
        video_data = videos[0]
    elif elements:
        video_data = elements[0]

    if not video_data:
        return None

    sources = video_data.get("sources", {}) or {}
    subtitles = (
        video_data.get("subtitlesVtt")
        or video_data.get("subtitles")
        or video_data.get("subtitlesTxt")
        or {}
    )

    # Coursera nests resolution entries inside sources["byResolution"]
    res_map = sources.get("byResolution")
    if not isinstance(res_map, dict):
        res_map = {k: v for k, v in sources.items() if k != "playlists"}

    best_url = None
    best_res = -1
    is_playlist = False

    for resolution, source_entry in res_map.items():
        if not isinstance(resolution, str):
            continue
        digits = re.sub(r"[^0-9]", "", resolution)
        res_num = int(digits) if digits else 0

        candidate_url = _extract_url_from_source(source_entry)
        if candidate_url and res_num >= best_res:
            best_res = res_num
            best_url = candidate_url

    # Fallback to HLS/DASH playlist if no direct MP4/WebM resolution URL was found
    if not best_url:
        playlists = sources.get("playlists", [])
        if isinstance(playlists, list):
            for pl in playlists:
                if isinstance(pl, dict) and pl.get("url"):
                    best_url = pl["url"]
                    is_playlist = True
                    break

    return {
        "video_url": best_url,
        "resolution": max(best_res, 0),
        "subtitles": subtitles,
        "is_playlist": is_playlist,
    }


def _cml_to_html(cml_text: str) -> str:
    """Convert Coursera CML (<co-content>) into clean standard HTML."""
    if not cml_text:
        return ""
    cleaned = re.sub(r"</?co-content[^>]*>", "", cml_text)
    cleaned = re.sub(r"<heading[^>]*>", "<h2>", cleaned)
    cleaned = re.sub(r"</heading>", "</h2>", cleaned)
    cleaned = re.sub(r"<text[^>]*>", "<p>", cleaned)
    cleaned = re.sub(r"</text>", "</p>", cleaned)
    return cleaned.strip()


def get_supplement_content(
    session: requests.Session, course_id: str, item_id: str
) -> dict | None:
    """Fetch reading/supplement content and assets."""
    raw_item_id = item_id.split("~")[-1] if "~" in item_id else item_id

    data = None
    endpoints = [
        (
            f"onDemandSupplements.v1/{course_id}~{raw_item_id}",
            {"includes": "asset", "fields": "openCourseAssets.v1(typeName),openCourseAssets.v1(definition)"},
        ),
        (
            f"onDemandSupplements.v1/{course_id}~{raw_item_id}",
            {"includes": "asset"},
        ),
    ]

    last_err = None
    for path, params in endpoints:
        try:
            data = api_get(session, path, params)
            break
        except requests.HTTPError as e:
            last_err = e
            log.debug(f"Supplement API fallback ({path}): {e}")

    if data is None:
        if last_err is not None and last_err.response is not None:
            status = last_err.response.status_code
            if status in (401, 403):
                log.warn(f"Access denied ({status}) fetching reading for item {raw_item_id}")
            else:
                log.debug(f"Supplement API failed ({status}) for item {raw_item_id}")
        return None

    elements = data.get("elements", [])
    linked = data.get("linked", {})
    assets = linked.get("openCourseAssets.v1", [])

    html_parts: list[str] = []
    asset_ids: list[str] = []
    direct_assets: list[dict[str, str]] = []

    # 1. Check elements directly (some responses embed content/definition here)
    for elem in elements:
        raw_content = elem.get("content")
        if isinstance(raw_content, str) and raw_content.strip():
            html_parts.append(_cml_to_html(raw_content))
        elif isinstance(raw_content, dict):
            defn = raw_content.get("definition", {}) or {}
            if defn.get("value"):
                html_parts.append(_cml_to_html(defn["value"]))
            if defn.get("assetId"):
                asset_ids.append(defn["assetId"])
        defn = elem.get("definition", {})
        if isinstance(defn, dict):
            if defn.get("value"):
                html_parts.append(_cml_to_html(defn["value"]))
            if defn.get("assetId"):
                asset_ids.append(defn["assetId"])

    # 2. Check linked openCourseAssets.v1 (where Coursera normally puts CML & asset refs)
    for asset in assets:
        type_name = asset.get("typeName", "")
        definition = asset.get("definition", {}) or {}

        if type_name in ("cml", "html", "text"):
            val = definition.get("value") or definition.get("html") or ""
            if val:
                html_parts.append(_cml_to_html(val))
        elif type_name == "asset":
            aid = definition.get("assetId")
            if aid:
                asset_ids.append(aid)
        elif definition.get("value"):
            html_parts.append(_cml_to_html(definition["value"]))

        direct_url = definition.get("url")
        if direct_url:
            direct_assets.append(
                {
                    "name": definition.get("name", "asset"),
                    "url": urljoin(COURSERA_ORIGIN, direct_url) if direct_url.startswith("/") else direct_url,
                }
            )

    combined_html = "\n".join(p for p in html_parts if p).strip()

    # 3. Extract any <asset id="..." /> tags embedded inside CML markup
    if combined_html:
        for match in re.finditer(r'<asset\b[^>]*\bid=["\']([^"\']+)["\']', combined_html):
            asset_ids.append(match.group(1))

    # 4. Resolve asset IDs via assets.v1 to actual downloadable URLs
    resolved: dict = {}
    if asset_ids:
        unique_ids = list(dict.fromkeys(asset_ids))
        resolved = get_asset_urls(session, unique_ids)
        for aid, info in resolved.items():
            url = info.get("url", "")
            if url:
                name = info.get("name", aid)
                ext = info.get("ext", "")
                if ext and not name.lower().endswith(f".{ext.lower()}"):
                    name = f"{name}.{ext}"
                direct_assets.append({"name": name, "url": url})

    asset_by_id: dict[str, str] = {}
    if asset_ids:
        for aid, info in resolved.items():
            if info.get("url"):
                nm = info.get("name", aid)
                ext = info.get("ext", "")
                if ext and not nm.lower().endswith(f".{ext.lower()}"):
                    nm = f"{nm}.{ext}"
                asset_by_id[aid] = nm
    return {
        "html": combined_html,
        "assets": direct_assets,
        "asset_by_id": asset_by_id,
    }


def rewrite_asset_tags(html_text: str, asset_name_by_id: dict[str, str]) -> str:
    """Replace <asset id="X"/> in reading HTML with a link to the downloaded file.
    v2.2: the old HTML kept raw <asset> tags, so readings showed broken
    placeholders even though the file was downloaded next to them."""
    def _repl(m: re.Match) -> str:
        aid = m.group(1)
        name = asset_name_by_id.get(aid)
        if not name:
            return f'<p><em>[Attached file: {html.escape(aid)} — see folder]</em></p>'
        return f'<p><a href="{html.escape(name)}">📎 {html.escape(name)}</a></p>'
    return re.sub(r'<asset\b[^>]*\bid=["\']([^"\']+)["\']\s*/?>', _repl, html_text)


def save_placeholder(les_dir: Path, item_prefix: str, item: dict, course_slug: str) -> Path:
    """Save a small .info.md for an item with no downloadable file
    (quiz / assignment / peer review / discussion ...). This is what makes
    the download 'complete': every item in _course_structure.json has a
    visible file in the folder, instead of silently vanishing."""
    item_name = sanitize_filename(item.get("name", "Unknown Item"), max_len=180)
    dest = les_dir / f"{item_prefix} - {item_name}.info.md"
    if dest.exists():
        return dest
    les_dir.mkdir(parents=True, exist_ok=True)
    url = f"https://www.coursera.org/learn/{course_slug}/item/{item.get('id','').split('~')[-1]}"
    summary = item.get("content_summary") or {}
    body = (
        f"# {item.get('name', 'Unknown Item')}\n\n"
        f"- Type: `{item.get('type', 'unknown')}`\n"
        f"- Item ID: `{item.get('id', '')}`\n"
        f"- Time: {format_time(item.get('time_commitment'))}\n"
        f"- Graded: {bool(item.get('is_required_for_passing', False))} | Optional: {bool(item.get('optional', False))}\n"
        + (f"- Group: {item.get('group')}\n" if item.get("group") else "")
        + f"- Locked: {item.get('is_locked', False)}"
        + (f" — {item.get('lock_reason')}" if item.get("lock_reason") else "") + "\n"
        f"- Coursera page: {url}\n\n"
        f"This item has no downloadable file on Coursera (quiz, assignment,\n"
        f"peer review or discussion). Complete it on the website.\n"
    )
    if isinstance(summary, dict) and summary:
        body += f"\n## Details\n\n```json\n{json.dumps(summary, indent=2, ensure_ascii=False)}\n```\n"
    dest.write_text(body, encoding="utf-8")
    return dest


def prune_empty_dirs(root: Path) -> int:
    """Delete empty lesson/module folders left when every item was locked
    or non-downloadable. Returns number removed."""
    removed = 0
    for d in sorted(root.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if d.is_dir() and not any(d.iterdir()):
            try:
                d.rmdir(); removed += 1
            except OSError:
                pass
    return removed


def format_time(minutes) -> str:
    """Coursera timeCommitment is in minutes. '8 min', '1h 12m', or '—'."""
    try:
        m = int(minutes or 0)
    except (TypeError, ValueError):
        return "—"
    if not m:
        return "—"
    if m < 60:
        return f"{m} min"
    return f"{m // 60}h {m % 60:02d}m"


def _type_label(item_type: str) -> str:
    return {
        "lecture": "Video", "supplement": "Reading", "notebook": "Lab",
        "gradedLti": "Lab", "quiz": "Quiz", "exam": "Exam",
        "assignment": "Assignment", "phasedPeer": "Peer Review",
        "peer": "Peer Review", "discussion": "Discussion",
        "programmingAssignment": "Programming Assignment",
    }.get(item_type, item_type.title() if item_type else "Item")


def _type_class(item_type: str) -> str:
    return {"lecture": "", "supplement": "reading", "quiz": "quiz",
            "exam": "quiz", "assignment": "quiz", "notebook": "lab",
            "gradedLti": "lab", "phasedPeer": "lab"}.get(item_type, "")


def vtt_to_txt(vtt_path: Path, txt_path: Path) -> bool:
    """Strip timestamps / tags from a .vtt/.srt file to make a plain .txt transcript.
    This is what the '.txt' next to each video is in v2.3."""
    try:
        text = vtt_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    lines: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line == "WEBVTT" or line.startswith("NOTE"):
            continue
        if re.match(r"^\d+$", line):
            continue
        if "-->" in line:
            continue
        line = re.sub(r"<[^>]+>", "", line)
        if not lines or lines[-1] != line:
            lines.append(line)
    if not lines:
        return False
    txt_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return True


def build_course_pages(course_dir: Path, slug: str, course_title: str,
                       course_info: dict, structure: list[dict],
                       records: list[dict], stats: dict) -> None:
    """Write index.html + README.md + syllabus.md for a course (v2.3).
    index.html is the offline Coursera page: header, weeks in order,
    lessons, item-type badges, duration, graded/optional/locked marks,
    and a link to each local file. Failed items are marked, not hidden."""
    from urllib.parse import quote as _quote
    rec_by_id = {r.get("id"): r for r in records}

    def _link(rel: str) -> str:
        return "/".join(_quote(part) for part in rel.split("/"))

    def _status(r: dict | None) -> str:
        if not r:
            return ""
        if r["status"] == "failed":
            return ' <em style="color:#b3261e">— failed, see _missing.txt</em>'
        if r["status"] == "skipped":
            return ' <em style="color:#888">— skipped</em>'
        return ""

    total_mins = sum(int((m.get("time_commitment") or 0)) for m in structure)
    desc = (course_info.get("description") or "").strip()
    html_parts = [f"""<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(course_title)} — Coursera (Offline)</title><style>
body{{font-family:-apple-system,'Segoe UI',Roboto,sans-serif;max-width:900px;margin:0 auto;padding:24px;color:#1f1f1f;line-height:1.5}}
header{{border-bottom:3px solid #0056d2;padding-bottom:16px}} h1{{margin:0 0 6px}} .meta{{color:#666}}
.badge{{display:inline-block;font-size:12px;font-weight:700;padding:2px 8px;border-radius:20px;background:#e8f0fe;color:#0056d2;margin-right:6px}}
.badge.quiz{{background:#fef3c7;color:#92400e}}.badge.reading{{background:#dcfce7;color:#166534}}.badge.lab{{background:#ede9fe;color:#5b21b6}}
.week{{margin-top:28px}} .week p.desc{{color:#555;margin-top:0}}
.lesson{{margin:16px 0 0}} .lesson h3{{font-size:16px;margin-bottom:6px}}
ul{{list-style:none;padding:0;margin:0}} li{{padding:8px 10px;border:1px solid #eee;border-radius:8px;margin-bottom:6px;display:flex;justify-content:space-between;gap:12px}}
li a{{color:#0056d2;text-decoration:none}} .dur{{color:#888;font-size:13px;white-space:nowrap}}
.tag{{font-size:11px;color:#666;border:1px solid #ddd;border-radius:10px;padding:0 6px;margin-left:6px}}
footer{{margin-top:32px;color:#888;font-size:13px;border-top:1px solid #eee;padding-top:12px}}
</style></head><body>
<header><h1>{html.escape(course_title)}</h1>
<div class="meta">{html.escape(slug)} &middot; {html.escape(course_info.get("workload") or "")} &middot; {", ".join(course_info.get("languages") or [])}</div>
{f"<p>{html.escape(desc)}</p>" if desc else ""}
<p><strong>Progress in this folder:</strong> {stats.get("downloaded_items", 0)} downloaded / placeholders &middot; {stats.get("failed", 0)} failed &middot; {stats.get("skipped", 0)} skipped — see <a href="_download_report.md">_download_report.md</a></p></header>"""]

    for mi, module in enumerate(structure, 1):
        objs = module.get("learning_objectives") or []
        html_parts.append(f'<section class="week"><h2>Week {mi} — {html.escape(module["name"])}</h2>')
        if module.get("description"):
            html_parts.append(f'<p class="desc">{html.escape(module["description"])}</p>')
        if objs:
            html_parts.append("<p class='desc'>You will learn: " + "; ".join(html.escape(str(o)) for o in objs) + "</p>")
        html_parts.append(f'<p class="desc">{format_time(module.get("time_commitment"))}</p>')
        for li, lesson in enumerate(module.get("lessons", []), 1):
            html_parts.append(f'<div class="lesson"><h3>{li}. {html.escape(lesson["name"])}</h3><ul>')
            for item in lesson.get("items", []):
                r = rec_by_id.get(item.get("id"))
                files = (r or {}).get("files") or []
                label = _type_label(item.get("type", ""))
                cls = _type_class(item.get("type", ""))
                tags = ""
                if item.get("is_required_for_passing"):
                    tags += '<span class="tag">Graded</span>'
                if item.get("optional"):
                    tags += '<span class="tag">Optional</span>'
                if item.get("is_locked"):
                    tags += '<span class="tag">Locked</span>'
                if item.get("group"):
                    tags += f'<span class="tag">{html.escape(item["group"])}</span>'
                if files:
                    main = files[0]
                    link = f'<a href="{_link(main)}">{html.escape(item["name"])}</a>'
                    # transcript / subtitle links for videos
                    extra = ""
                    for f in files[1:]:
                        if f.endswith(".txt"):
                            extra += f' — transcript: <a href="{_link(f)}">.txt</a>'
                        elif f.endswith((".srt", ".vtt")):
                            extra += f' · subtitles: {html.escape(Path(f).suffix)}'
                else:
                    link = html.escape(item["name"])
                    extra = ""
                html_parts.append(
                    f'<li><span><span class="badge {cls}">{label}</span>{link}{tags}{extra}{_status(r)}</span>'
                    f'<span class="dur">{format_time(item.get("time_commitment"))}</span></li>')
            html_parts.append("</ul></div>")
        html_parts.append("</section>")

    html_parts.append('<footer>Offline copy for personal study &middot; Open <b>index.html</b> in any browser &middot; Verify with <b>--verify</b> &middot; Full file list in <b>_manifest.json</b></footer></body></html>')
    (course_dir / "index.html").write_text("\n".join(html_parts), encoding="utf-8")

    # README.md (course) + syllabus.md
    readme = [f"# {course_title}", ""]
    if desc:
        readme += [desc, ""]
    if course_info.get("workload"):
        readme.append(f"**Workload:** {course_info['workload']}")
    if course_info.get("languages"):
        readme.append(f"**Language:** {', '.join(course_info['languages'])}")
    readme += ["", "## How this folder mirrors Coursera", "",
               "- `index.html` — open this first. It is the offline syllabus, like the Coursera course page.",
               "- One folder per Coursera module (week), in Coursera order.",
               "- Inside each week: one folder per lesson, inside each lesson: one file per item, in Coursera order.",
               "- Video / Reading / Quiz / Lab are shown as badges in `index.html`, like Coursera's icons.",
               "- Quizzes and assignments have no file on Coursera, so they get a `.info.md` with instructions and a link back to Coursera.", ""]
    (course_dir / "README.md").write_text("\n".join(readme), encoding="utf-8")

    syl = [f"# Syllabus — {course_title}", ""]
    for mi, module in enumerate(structure, 1):
        syl.append(f"## Week {mi} — {module['name']} ({format_time(module.get('time_commitment'))})")
        if module.get("description"):
            syl.append(module["description"])
        for li, lesson in enumerate(module.get("lessons", []), 1):
            syl.append(f"- {lesson['name']}")
            for item in lesson.get("items", []):
                r = rec_by_id.get(item.get("id"))
                st = (r or {}).get("status", "")
                syl.append(f"  - [{_type_label(item.get('type',''))}] {item['name']} ({format_time(item.get('time_commitment'))})" + (f" — {st}" if st else ""))
        syl.append("")
    (course_dir / "syllabus.md").write_text("\n".join(syl), encoding="utf-8")


def write_manifest(course_dir: Path, slug: str, course_title: str, structure: list[dict],
                   records: list[dict], stats: dict) -> Path:
    """Write _manifest.json + _download_report.md + _missing.txt (v2.2).
    The manifest is the source of truth for --verify: one record per item
    with its expected files and status."""
    manifest = {
        "course": course_title, "slug": slug, "version": VERSION,
        "total_items": len(records),
        "downloaded": sum(1 for r in records if r["status"] == "downloaded"),
        "placeholder": sum(1 for r in records if r["status"] == "placeholder"),
        "skipped": sum(1 for r in records if r["status"] == "skipped"),
        "failed": sum(1 for r in records if r["status"] == "failed"),
        "stats": stats,
        "items": records,
    }
    (course_dir / "_manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    missing = [r for r in records if r["status"] in ("failed", "skipped")]
    if missing:
        lines = [f"{r['module']} / {r['lesson']} / {r['name']} [{r['type']}] — {r['status']}: {r.get('reason','')}" for r in missing]
        (course_dir / "_missing.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    elif (course_dir / "_missing.txt").exists():
        (course_dir / "_missing.txt").unlink()
    report = [
        f"# Download report — {course_title}", "",
        f"- Total items: {len(records)}",
        f"- Downloaded: {manifest['downloaded']} | Placeholders (quiz/assignment): {manifest['placeholder']}",
        f"- Skipped: {manifest['skipped']} | Failed: {manifest['failed']}", "",
        "Re-run the same command to retry only the failed items, or run",
        "`--verify` to check every file without re-downloading.",
    ]
    if missing:
        report += ["", "## Missing / failed", ""] + [f"- {l}" for l in lines]
    (course_dir / "_download_report.md").write_text("\n".join(report) + "\n", encoding="utf-8")
    return course_dir / "_manifest.json"


def normalize_slug(value: str, kind: str = "learn") -> str:
    """Accept a bare slug or a full Coursera URL and return the slug.

    Interactive mode already did this; CLI --course/--spec did not, so
    pasting https://www.coursera.org/learn/<slug> failed as 'not found'.
    """
    value = (value or "").strip()
    m = re.search(rf"coursera\.org/{kind}/([A-Za-z0-9_-]+)", value)
    if m:
        return m.group(1)
    # Bare slug possibly with trailing slash / query / fragment pasted in.
    return value.strip("/").split("/")[0].split("?")[0].split("#")[0]


def verify_course(course_dir: Path) -> dict:
    """Check a previously downloaded course against its _manifest.json.
    Returns {'ok': int, 'missing': [records], 'total': int}."""
    mpath = course_dir / "_manifest.json"
    if not mpath.exists():
        return {"ok": 0, "missing": [], "total": 0, "error": "no _manifest.json — re-download with v2.2 or later"}
    try:
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": 0, "missing": [], "total": 0, "error": f"unreadable _manifest.json ({exc})"}
    if not manifest.get("items"):
        return {"ok": 0, "missing": [], "total": 0, "error": "_manifest.json lists no items — nothing was verified"}
    missing: list[dict] = []
    ok = 0
    for rec in manifest.get("items", []):
        # Failed / skipped items have no files, but they are NOT complete:
        # counting them as OK made --verify say "complete" for a course
        # whose _missing.txt listed failed or locked items. Only a
        # downloaded / placeholder item whose files are all present and
        # non-empty counts as OK.
        if rec.get("status") in ("failed", "skipped"):
            missing.append(rec)
            continue
        files = rec.get("files", [])
        if not files:
            missing.append(rec)
            continue
        good = all((course_dir / f).exists() and (course_dir / f).stat().st_size > 0 for f in files)
        if good:
            ok += 1
        else:
            missing.append(rec)
    return {"ok": ok, "missing": missing, "total": len(manifest.get("items", []))}


def get_asset_urls(session: requests.Session, asset_ids: list[str]) -> dict:
    """Resolve asset IDs to download URLs."""
    if not asset_ids:
        return {}

    try:
        ids_param = ",".join(asset_ids)
        data = api_get(
            session,
            "assets.v1",
            {"ids": ids_param, "fields": "fileExtension,name,url"},
        )
        result = {}
        for elem in data.get("elements", []):
            result[elem["id"]] = {
                "name": elem.get("name", elem["id"]),
                "url": elem.get("url", {}).get("url", ""),
                "ext": elem.get("fileExtension", ""),
            }
        return result
    except requests.HTTPError:
        return {}


# ─── Specialization handling ─────────────────────────────────────────────────


def get_specialization_info(
    session: requests.Session, spec_slug: str
) -> dict[str, Any]:
    """Get specialization title and ordered list of courses."""
    try:
        data = api_get(
            session,
            "onDemandSpecializations.v1",
            {
                "q": "slug",
                "slug": spec_slug,
                "includes": "courses",
                "fields": "name,courseIds,onDemandCourses.v1(slug,name)",
            },
        )
    except requests.HTTPError:
        log.error(f"Specialization not found: {spec_slug}")
        sys.exit(1)

    elements = data.get("elements", [])
    if not elements:
        log.error(f"Specialization not found: {spec_slug}")
        sys.exit(1)

    spec_name = elements[0].get("name") or spec_slug
    linked = data.get("linked", {})
    courses_linked = {c["id"]: c for c in linked.get("onDemandCourses.v1", [])}
    course_ids = elements[0].get("courseIds", [])

    courses = []
    for cid in course_ids:
        course = courses_linked.get(cid, {})
        slug = course.get("slug", "")
        name = course.get("name", cid)
        if slug:
            courses.append({"slug": slug, "name": name})
            log.info(f"  Specialization course: {name} ({slug})")

    return {"name": spec_name, "slug": spec_slug, "courses": courses}


def get_specialization_courses(
    session: requests.Session, spec_slug: str
) -> list[str]:
    """Get ordered list of course slugs in a specialization."""
    return [c["slug"] for c in get_specialization_info(session, spec_slug)["courses"]]


# ─── Main download orchestrator ──────────────────────────────────────────────


def enrich_unknown_items(
    session: requests.Session, course_id: str, structure: list[dict]
) -> None:
    """If any items came back as 'unknown' from linked materials, resolve them via items API."""
    unknown_items = [
        item
        for mod in structure
        for les in mod["lessons"]
        for item in les["items"]
        if item.get("type") == "unknown" and item.get("id")
    ]
    if not unknown_items:
        return

    log.info(f"Resolving metadata for {len(unknown_items)} course items...")
    by_raw_id = {}
    for item in unknown_items:
        raw_id = item["id"].split("~")[-1]
        by_raw_id.setdefault(raw_id, []).append(item)

    raw_ids = list(by_raw_id.keys())
    batch_size = 25
    for i in range(0, len(raw_ids), batch_size):
        batch = raw_ids[i : i + batch_size]
        composite_ids = ",".join(f"{course_id}~{rid}" for rid in batch)
        data = None
        for endpoint in ("onDemandCourseMaterialItems.v2", "onDemandCourseMaterialItems.v1"):
            try:
                data = api_get(session, endpoint, {"ids": composite_ids})
                if data.get("elements"):
                    break
            except requests.HTTPError as e:
                log.debug(f"{endpoint} batch lookup failed: {e}")
        if not data:
            continue
        for elem in data.get("elements", []):
            rid = elem.get("id", "").split("~")[-1]
            content_summary = elem.get("contentSummary") or elem.get("content") or {}
            if not isinstance(content_summary, dict):
                content_summary = {}
            resolved_type = content_summary.get("typeName") or elem.get("typeName") or "unknown"
            for target in by_raw_id.get(rid, []):
                target["name"] = elem.get("name", target["name"])
                target["type"] = resolved_type
                target["is_locked"] = elem.get("isLocked", False)
                target["lock_reason"] = elem.get("itemLockedReasonCode", "")
                target["content_summary"] = content_summary


def download_course(
    session: requests.Session,
    slug: str,
    output_dir: Path,
    skip_videos: bool = False,
    subtitles: bool = True,
    overwrite: bool = False,
    folder_prefix: str = "",
):
    """Download an entire course by slug, preserving Coursera's original structure."""
    slug = normalize_slug(slug, "learn")
    console = Console() if HAS_RICH else None

    # 1. Resolve course metadata (ID + original Coursera title)
    log.info(f"Resolving course: {slug}")
    course_info = get_course_info(session, slug)
    course_id = course_info["id"]
    course_title = course_info["name"]
    log.debug(f"Course ID: {course_id} | Title: {course_title}")

    if console:
        console.print(Panel(
            f"[bold white]📥 Downloading: [cyan]{rich_escape(course_title)}[/cyan]\n[dim]Slug: {rich_escape(slug)}[/]",
            expand=False,
        ))
    else:
        print(f"\n{'='*60}")
        print(f"  📥 Downloading: {course_title} ({slug})")
        print(f"{'='*60}\n")

    # 2. Get course materials/structure
    log.info("Fetching course structure...")
    try:
        materials = get_course_materials(session, slug)
    except requests.HTTPError:
        log.debug("Trying with course ID instead of slug...")
        try:
            materials = get_course_materials(session, course_id)
        except requests.HTTPError:
            materials = get_course_materials_by_id(session, course_id)

    structure = parse_course_structure(materials)

    if not structure:
        log.warn(f"No course materials found for {slug}. You may not be enrolled.")
        return

    enrich_unknown_items(session, course_id, structure)

    total_modules = len(structure)
    all_items = [
        item
        for mod in structure
        for les in mod["lessons"]
        for item in les["items"]
    ]
    total_items = len(all_items)
    downloadable_types = set(DOWNLOADABLE_TYPES)
    if not skip_videos:
        downloadable_types.add("lecture")
    # v2.2: every item should end as downloaded OR placeholder, so the
    # completeness denominator is total_items, not just file types.
    downloadable_items = total_items

    log.success(
        f"Found {total_modules} modules, {total_items} total items "
        f"({downloadable_items} downloadable)"
    )

    # 3. Create course directory matching Coursera's original title
    dir_max = 70 if os.name == "nt" else 150
    file_max = 90 if os.name == "nt" else 180
    course_folder_label = f"{folder_prefix} - {course_title}" if folder_prefix else course_title
    course_dir = output_dir / sanitize_filename(course_folder_label, max_len=dir_max)
    course_dir.mkdir(parents=True, exist_ok=True)

    # Save course structure as JSON for reference
    struct_file = course_dir / "_course_structure.json"
    with open(struct_file, "w", encoding="utf-8") as f:
        json.dump(structure, f, indent=2, ensure_ascii=False)

    # 4. Iterate and download in exact Coursera order (Course -> Module -> Lesson -> Item)
    stats = {
        "videos": 0,
        "readings": 0,
        "subtitles": 0,
        "assets": 0,
        "downloaded_items": 0,
        "skipped": 0,
        "failed": 0,
    }
    records: list[dict] = []          # one per item, for _manifest.json
    retry_queue: list[dict] = []      # failed videos, retried once at the end
    processed_items = 0

    def _rel(path: Path) -> str:
        try:
            return str(path.relative_to(course_dir))
        except ValueError:
            return path.name

    def _record(item, module, lesson, status, files=None, reason=""):
        records.append({
            "module": module.get("name", ""), "lesson": lesson.get("name", ""),
            "name": item.get("name", ""), "type": item.get("type", "unknown"),
            "id": item.get("id", ""), "status": status,
            "files": files or [], "reason": reason,
            # v2.3: Coursera metadata, used by index.html / syllabus.md
            "time_commitment": item.get("time_commitment"),
            "optional": bool(item.get("optional", False)),
            "graded": bool(item.get("is_required_for_passing", False)),
            "locked": bool(item.get("is_locked", False)),
            "group": item.get("group") or "",
        })

    for mod_idx, module in enumerate(structure, 1):
        mod_prefix = prefix_num(mod_idx, total_modules)
        mod_name = sanitize_filename(f"{mod_prefix} - {module['name']}", max_len=dir_max)
        mod_dir = course_dir / mod_name
        mod_dir.mkdir(parents=True, exist_ok=True)
        # v2.3: one README per week, like Coursera's week intro.
        _wr = [f"# {module['name']}", ""]
        if module.get("description"):
            _wr += [module["description"], ""]
        if module.get("learning_objectives"):
            _wr += ["## What you will learn", ""] + [f"- {o}" for o in module["learning_objectives"]] + [""]
        _wr.append(f"Time: {format_time(module.get('time_commitment'))}" + ("  |  Optional" if module.get("optional") else ""))
        (mod_dir / "README.md").write_text("\n".join(_wr) + "\n", encoding="utf-8")

        start_pct = (processed_items / total_items * 100.0) if total_items else 0.0
        log.info(f"Module {mod_idx}/{total_modules} ({start_pct:.1f}%): {module['name']}")

        for les_idx, lesson in enumerate(module["lessons"], 1):
            les_prefix = prefix_num(les_idx, len(module["lessons"]))
            les_name = sanitize_filename(f"{les_prefix} - {lesson['name']}", max_len=dir_max)
            les_dir = mod_dir / les_name
            les_dir.mkdir(parents=True, exist_ok=True)

            for item_idx, item in enumerate(lesson["items"], 1):
                processed_items += 1
                total_pct = (processed_items / total_items * 100.0) if total_items else 100.0
                pct_tag = f"[{processed_items}/{total_items} | {total_pct:5.1f}%]"

                item_prefix = prefix_num(item_idx, len(lesson["items"]))
                item_name = sanitize_filename(item["name"], max_len=file_max)
                item_type = item["type"]

                log.debug(f"  {pct_tag} [{item_type}] {item_name}")

                # ── Video / Lecture ──
                if item_type == "lecture" and not skip_videos:
                    video_info = get_video_info(session, course_id, item["id"])
                    if video_info and video_info.get("video_url"):
                        video_dest = les_dir / f"{item_prefix} - {item_name}.mp4"

                        if video_info.get("is_playlist"):
                            success = download_video_ytdlp(
                                session,
                                video_info["video_url"],
                                video_dest,
                                subtitles=subtitles,
                                overwrite=overwrite,
                            )
                        else:
                            success = download_file(
                                session,
                                video_info["video_url"],
                                video_dest,
                                desc=f"[{total_pct:5.1f}%] {item_name}",
                                overwrite=overwrite,
                            )
                            if not success:
                                success = download_video_ytdlp(
                                    session,
                                    video_info["video_url"],
                                    video_dest,
                                    subtitles=subtitles,
                                    overwrite=overwrite,
                                )

                        _video_files = [_rel(video_dest)] if success else []
                        if success:
                            stats["videos"] += 1
                            stats["downloaded_items"] += 1
                            log.success(f"  {pct_tag} Video: {video_dest.name}")
                        else:
                            stats["failed"] += 1
                            retry_queue.append({"les_dir": les_dir, "prefix": item_prefix,
                                "name": item_name, "url": video_info["video_url"],
                                "is_playlist": video_info.get("is_playlist"),
                                "item": item, "module": module, "lesson": lesson})
                            _record(item, module, lesson, "failed", [], "video download failed")
                            log.warn(f"  {pct_tag} Video failed: {item_name}")

                        # Download subtitles (+ plain .txt transcript, v2.3)
                        if subtitles and video_info.get("subtitles"):
                            for lang, sub_url in video_info["subtitles"].items():
                                actual_url = (
                                    sub_url
                                    if isinstance(sub_url, str)
                                    else sub_url.get("url", "")
                                    if isinstance(sub_url, dict)
                                    else ""
                                )
                                if actual_url:
                                    sub_dest = les_dir / f"{item_prefix} - {item_name}.{sanitize_filename(lang)}.vtt"
                                    if download_file(session, actual_url, sub_dest, desc=f"[{total_pct:5.1f}%] Sub ({lang})", overwrite=overwrite):
                                        stats["subtitles"] += 1
                                        _video_files.append(_rel(sub_dest))
                                        # .txt transcript from the .vtt — what
                                        # Coursera shows as "Transcript" under a video.
                                        txt_dest = les_dir / f"{item_prefix} - {item_name}.{sanitize_filename(lang)}.txt"
                                        if vtt_to_txt(sub_dest, txt_dest):
                                            _video_files.append(_rel(txt_dest))
                        if success:
                            _record(item, module, lesson, "downloaded", _video_files)

                    else:
                        reason = item.get("lock_reason") or ("locked" if item.get("is_locked") else "no stream / access denied")
                        log.warn(f"  {pct_tag} Skipped video ({reason}): {item_name}")
                        stats["skipped"] += 1
                        _record(item, module, lesson, "skipped", [], reason)

                # ── Supplement / Reading ──
                elif item_type == "supplement":
                    supp = get_supplement_content(session, course_id, item["id"])
                    if supp and (supp.get("html") or supp.get("assets")):
                        reading_done = False
                        html_content = rewrite_asset_tags(
                            supp.get("html", ""), supp.get("asset_by_id", {}))
                        if html_content:
                            reading_dest = les_dir / f"{item_prefix} - {item_name}.html"
                            if not reading_dest.exists() or overwrite:
                                full_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{html.escape(item_name)}</title>
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
               max-width: 800px; margin: 2rem auto; padding: 0 1rem; line-height: 1.6;
               color: #333; }}
        img {{ max-width: 100%; height: auto; }}
        pre {{ background: #f5f5f5; padding: 1rem; overflow-x: auto; border-radius: 4px; }}
        code {{ background: #f0f0f0; padding: 0.2em 0.4em; border-radius: 3px; }}
        a {{ color: #0056b3; }}
    </style>
</head>
<body>
<h1>{html.escape(item_name)}</h1>
{html_content}
</body>
</html>"""
                                with open(reading_dest, "w", encoding="utf-8") as f:
                                    f.write(full_html)
                                stats["readings"] += 1
                                reading_done = True
                                log.success(f"  {pct_tag} Reading: {reading_dest.name}")
                            else:
                                stats["readings"] += 1
                                reading_done = True
                                log.debug(f"  {pct_tag} Skipping reading (exists): {reading_dest.name}")

                        _asset_files = []
                        for asset in supp.get("assets", []):
                            asset_name_clean = sanitize_filename(asset["name"], max_len=file_max)
                            asset_dest = les_dir / f"{item_prefix} - {asset_name_clean}"
                            if download_file(session, asset["url"], asset_dest, desc=f"[{total_pct:5.1f}%] {asset['name']}", overwrite=overwrite):
                                stats["assets"] += 1
                                reading_done = True
                                # Record attachments in the manifest too, so
                                # --verify checks them (and an asset-only
                                # reading is not recorded with no files).
                                _asset_files.append(_rel(asset_dest))

                        if reading_done:
                            stats["downloaded_items"] += 1
                            _files = []
                            _rd = les_dir / f"{item_prefix} - {item_name}.html"
                            if _rd.exists():
                                _files.append(_rel(_rd))
                            _files += [f for f in _asset_files if f not in _files]
                            _record(item, module, lesson, "downloaded", _files)
                        else:
                            stats["skipped"] += 1
                            _record(item, module, lesson, "skipped", [], "reading empty")

                    else:
                        reason = item.get("lock_reason") or ("locked" if item.get("is_locked") else "empty or access denied")
                        log.warn(f"  {pct_tag} Skipped reading ({reason}): {item_name}")
                        stats["skipped"] += 1
                        _record(item, module, lesson, "skipped", [], reason)

                # ── Labs / Notebooks ──
                elif item_type in ("notebook", "gradedLti"):
                    try:
                        data = api_get(
                            session,
                            f"onDemandLtiDescriptions.v1/{course_id}~{item['id'].split('~')[-1]}",
                        )
                        elements = data.get("elements", [])
                        if elements:
                            meta_dest = les_dir / f"{item_prefix} - {item_name}_info.json"
                            with open(meta_dest, "w", encoding="utf-8") as f:
                                json.dump(elements[0], f, indent=2, ensure_ascii=False)
                            stats["assets"] += 1
                            stats["downloaded_items"] += 1
                            _record(item, module, lesson, "downloaded", [_rel(meta_dest)],
                                    "lab metadata only — open the .ipynb / lab on Coursera")
                            log.success(f"  {pct_tag} Lab info: {meta_dest.name}")
                        else:
                            stats["skipped"] += 1
                            _record(item, module, lesson, "skipped", [], "no lab info returned")
                    except requests.HTTPError:
                        stats["skipped"] += 1
                        _record(item, module, lesson, "skipped", [], "lab API failed")

                else:
                    if item_type in NON_FILE_TYPES:
                        ph = save_placeholder(les_dir, item_prefix, item, slug)
                        stats["downloaded_items"] += 1
                        _record(item, module, lesson, "placeholder", [_rel(ph)],
                                "no file on Coursera — see .info.md")
                        log.info(f"  {pct_tag} Placeholder ({item_type}): {ph.name}")
                    else:
                        log.debug(f"  {pct_tag} Skipped ({item_type}): {item_name}")
                        stats["skipped"] += 1
                        _reason = ("video skipped (--skip-videos)"
                                   if item_type == "lecture" and skip_videos
                                   else f"unsupported type: {item_type}")
                        _record(item, module, lesson, "skipped", [], _reason)

                # Small delay to be respectful
                time.sleep(0.3)

        mod_pct = (processed_items / total_items * 100.0) if total_items else 100.0
        log.info(
            f"Finished Module {mod_idx}/{total_modules} — "
            f"Total progress: {mod_pct:.1f}% ({processed_items}/{total_items} items)"
        )

    # 4b. Retry pass (v2.2): one retry for failed videos, then fix the records.
    if retry_queue:
        log.info(f"Retrying {len(retry_queue)} failed video(s)...")
        for rq in retry_queue:
            time.sleep(2)
            vd = rq["les_dir"] / f"{rq['prefix']} - {sanitize_filename(rq['name'], max_len=file_max)}.mp4"
            ok = download_video_ytdlp(session, rq["url"], vd, subtitles=subtitles, overwrite=True)
            if ok:
                stats["failed"] -= 1
                stats["videos"] += 1
                stats["downloaded_items"] += 1
                for rec in records:
                    if rec["id"] == rq["item"]["id"] and rec["status"] == "failed":
                        rec["status"] = "downloaded"; rec["files"] = [_rel(vd)]; rec["reason"] = "succeeded on retry"
                log.success(f"  Retry OK: {vd.name}")

    pruned = prune_empty_dirs(course_dir)
    if pruned:
        log.debug(f"Pruned {pruned} empty folder(s)")
    write_manifest(course_dir, slug, course_title, structure, records, stats)
    # v2.3: index.html + README.md + syllabus.md — the offline Coursera page.
    # Note: prune runs before this, so index/README are never pruned away.
    build_course_pages(course_dir, slug, course_title, course_info, structure, records, stats)

    # 5. Print summary
    processed_pct = (processed_items / total_items * 100.0) if total_items else 100.0
    dl_pct = (
        (stats["downloaded_items"] / downloadable_items * 100.0)
        if downloadable_items
        else 0.0
    )

    if HAS_RICH:
        summary = Table(title="📊 Download Summary", show_lines=False)
        summary.add_column("Type", style="bold")
        summary.add_column("Count", justify="right", style="cyan")
        summary.add_row("Total Progress", f"{processed_pct:.1f}% ({processed_items}/{total_items})")
        summary.add_row("Downloaded %", f"{dl_pct:.1f}% ({stats['downloaded_items']}/{downloadable_items})")
        summary.add_row("Videos", str(stats["videos"]))
        summary.add_row("Subtitles", str(stats["subtitles"]))
        summary.add_row("Readings", str(stats["readings"]))
        summary.add_row("Assets/Labs", str(stats["assets"]))
        summary.add_row("Skipped", str(stats["skipped"]))
        summary.add_row("Failed", str(stats["failed"]))
        Console().print(summary)
        Console().print(f"\n[bold green]✔ Course saved to:[/] {course_dir}\n")
    else:
        print(f"\n--- Download Summary ---")
        print(f"  Total Progress: {processed_pct:.1f}% ({processed_items}/{total_items})")
        print(f"  Downloaded %:   {dl_pct:.1f}% ({stats['downloaded_items']}/{downloadable_items})")
        print(f"  Videos:         {stats['videos']}")
        print(f"  Subtitles:      {stats['subtitles']}")
        print(f"  Readings:       {stats['readings']}")
        print(f"  Assets/Labs:    {stats['assets']}")
        print(f"  Skipped:        {stats['skipped']}")
        print(f"  Failed:         {stats['failed']}")
        print(f"  Saved to:       {course_dir}\n")
        print(f"  Manifest:       {course_dir / '_manifest.json'}")
        print(f"  Report:         {course_dir / '_download_report.md'}\n")

    return stats


# ─── Interactive mode ─────────────────────────────────────────────────────────


def interactive_auth_prompt() -> requests.Session:
    """Interactively ask the user how they want to authenticate."""
    console = Console() if HAS_RICH else None

    if console:
        console.print()
        console.print(Panel(
            "[bold white]🔐 Authentication[/]\n\n"
            "Coursera uses secure login (Google SSO, MFA, etc.) so this tool\n"
            "authenticates using your browser session cookie.\n\n"
            "[bold cyan]How to get your CAUTH cookie:[/]\n"
            "  [dim]1.[/] Log into [link=https://www.coursera.org]coursera.org[/link] in your browser\n"
            "  [dim]2.[/] Press [bold]F12[/] → Application → Cookies → coursera.org\n"
            "  [dim]3.[/] Find the cookie named [bold yellow]CAUTH[/] and copy its value",
            expand=False,
            border_style="yellow",
            padding=(1, 2),
        ))
        console.print()
    else:
        print()
        print("  ┌─────────────────────────────────────────────────┐")
        print("  │  🔐 Authentication                              │")
        print("  │                                                  │")
        print("  │  How to get your CAUTH cookie:                   │")
        print("  │  1. Log into coursera.org in your browser        │")
        print("  │  2. Press F12 → Application → Cookies            │")
        print("  │  3. Copy the CAUTH cookie value                  │")
        print("  └─────────────────────────────────────────────────┘")
        print()

    # Ask authentication method
    if HAS_RICH:
        console.print("  [bold]Choose authentication method:[/]")
        console.print("    [yellow]1[/] → Paste CAUTH cookie value")
        console.print("    [yellow]2[/] → Provide path to cookies.txt file")
        console.print()
    else:
        print("  Choose authentication method:")
        print("    1 → Paste CAUTH cookie value")
        print("    2 → Provide path to cookies.txt file")
        print()

    auth_choice = prompt_choice("Enter choice", ["1", "2"])

    if auth_choice == "1":
        cauth = prompt_input("Paste your CAUTH cookie value", password=True)
        if not cauth.strip():
            log.error("CAUTH cookie cannot be empty.")
            sys.exit(1)
        log.info("Setting up authenticated session...")
        session = build_session(cauth=cauth.strip())
    else:
        cookies_path = clean_path_input(prompt_input("Enter path to cookies.txt file"))
        if not cookies_path:
            log.error("Cookies file path cannot be empty.")
            sys.exit(1)
        log.info("Setting up authenticated session...")
        session = build_session(cookies_file=cookies_path)

    # Verify
    verify_auth(session)
    return session


def interactive_main_menu(session: requests.Session, output_dir: Path):
    """Show the main interactive menu after authentication."""
    console = Console() if HAS_RICH else None

    while True:
        # Print menu
        if console:
            console.print()
            console.print(Panel(
                "[bold white]📋 What would you like to do?[/]\n\n"
                "  [bold yellow]1[/] → [white]Browse & download from my enrolled courses[/]\n"
                "  [bold yellow]2[/] → [white]Download a course by name / URL slug[/]\n"
                "  [bold yellow]3[/] → [white]Download an entire specialization[/]\n"
                "  [bold yellow]4[/] → [white]Download ALL my enrolled courses[/]\n"
                "  [bold yellow]5[/] → [white]Exit[/]",
                expand=False,
                border_style="cyan",
                title="[bold cyan]Main Menu",
                padding=(1, 2),
            ))
            console.print()
        else:
            print()
            print("  ╔════════════════════════════════════════════════╗")
            print("  ║  📋 What would you like to do?                 ║")
            print("  ║                                                ║")
            print("  ║   1 → Browse & download from enrolled courses  ║")
            print("  ║   2 → Download a course by name / URL slug     ║")
            print("  ║   3 → Download an entire specialization        ║")
            print("  ║   4 → Download ALL my enrolled courses         ║")
            print("  ║   5 → Exit                                     ║")
            print("  ╚════════════════════════════════════════════════╝")
            print()

        choice = prompt_choice("Enter your choice", ["1", "2", "3", "4", "5"])

        # ── Option 1: Browse enrolled courses and pick one ──
        if choice == "1":
            interactive_browse_enrolled(session, output_dir)

        # ── Option 2: Enter course slug manually ──
        elif choice == "2":
            interactive_download_by_slug(session, output_dir)

        # ── Option 3: Download specialization ──
        elif choice == "3":
            interactive_download_specialization(session, output_dir)

        # ── Option 4: Download all ──
        elif choice == "4":
            interactive_download_all(session, output_dir)

        # ── Option 5: Exit ──
        elif choice == "5":
            log.success("Goodbye! 👋")
            sys.exit(0)


def interactive_browse_enrolled(session: requests.Session, output_dir: Path):
    """Option 1: List enrolled courses, let user pick one to download."""
    console = Console() if HAS_RICH else None

    log.info("Fetching your enrolled courses...")
    courses = get_enrolled_courses(session)

    if not courses:
        log.warn("No enrolled courses found on your account.")
        return

    # Display the courses
    display_enrolled_courses(courses)

    # Let user pick
    if console:
        console.print("  [bold]Enter the number of the course you want to download.[/]")
        console.print("  [dim]Or type [bold]0[/dim] to go back to the menu.[/]")
        console.print()
    else:
        print("  Enter the number of the course to download.")
        print("  Or type 0 to go back.")
        print()

    course_num = prompt_int("Course number", min_val=0, max_val=len(courses))

    if course_num == 0:
        return

    selected = courses[course_num - 1]

    if console:
        console.print()
        console.print(f"  [bold green]Selected:[/] [bold white]{selected['name']}[/] ([cyan]{selected['slug']}[/])")
        console.print()
    else:
        print(f"\n  Selected: {selected['name']} ({selected['slug']})\n")

    # Ask output directory
    custom_dir = clean_path_input(prompt_input(f"Output directory (press Enter for '{output_dir}')"))
    if custom_dir:
        output_dir = Path(custom_dir).expanduser().resolve()

    output_dir.mkdir(parents=True, exist_ok=True)

    # Download!
    download_course(
        session=session,
        slug=selected["slug"],
        output_dir=output_dir,
        skip_videos=False,
        subtitles=True,
        overwrite=False,
    )

    # Ask if they want to download another
    if console:
        console.print()
    again = prompt_choice("Download another course?", ["y", "n"])
    if again == "y":
        interactive_browse_enrolled(session, output_dir)


def interactive_download_by_slug(session: requests.Session, output_dir: Path):
    """Option 2: User types a course name/slug to download."""
    console = Console() if HAS_RICH else None

    if console:
        console.print()
        console.print(Panel(
            "[bold white]Enter the course slug from its Coursera URL.[/]\n\n"
            "[dim]Example:[/]\n"
            "  URL:  https://www.coursera.org/learn/[bold cyan]machine-learning[/]\n"
            "  Slug: [bold cyan]machine-learning[/]",
            expand=False,
            border_style="cyan",
            padding=(1, 2),
        ))
        console.print()
    else:
        print()
        print("  Enter the course slug from its Coursera URL.")
        print("  Example URL: https://www.coursera.org/learn/machine-learning")
        print("  Slug: machine-learning")
        print()

    slug_input = prompt_input("Course slug (or full URL)")

    if not slug_input.strip():
        log.warn("No course slug entered.")
        return

    # Extract slug from URL if user pasted a full URL
    slug = slug_input.strip()
    url_match = re.search(r"coursera\.org/learn/([a-zA-Z0-9_-]+)", slug)
    if url_match:
        slug = url_match.group(1)
        log.info(f"Extracted slug from URL: {slug}")

    # Ask output directory
    custom_dir = clean_path_input(prompt_input(f"Output directory (press Enter for '{output_dir}')"))
    if custom_dir:
        output_dir = Path(custom_dir).expanduser().resolve()

    output_dir.mkdir(parents=True, exist_ok=True)

    download_course(
        session=session,
        slug=slug,
        output_dir=output_dir,
        skip_videos=False,
        subtitles=True,
        overwrite=False,
    )


def download_specialization(
    session: requests.Session,
    spec_slug: str,
    output_dir: Path,
    skip_videos: bool = False,
    subtitles: bool = True,
    overwrite: bool = False,
) -> bool:
    """Download an entire specialization preserving its original title and course order."""
    spec_slug = normalize_slug(spec_slug, "specializations")
    log.info(f"Fetching specialization: {spec_slug}")
    spec_info = get_specialization_info(session, spec_slug)
    spec_courses = spec_info["courses"]
    if not spec_courses:
        log.error("No courses found in this specialization.")
        return False

    dir_max = 70 if os.name == "nt" else 150
    spec_dir = output_dir / sanitize_filename(spec_info["name"], max_len=dir_max)
    spec_dir.mkdir(parents=True, exist_ok=True)

    total = len(spec_courses)
    for idx, c in enumerate(spec_courses, 1):
        pct = ((idx - 1) / total) * 100.0
        log.info(f"\n{'='*50}")
        log.info(f"Course {idx}/{total} ({pct:.1f}% overall): {c['name']}")
        log.info(f"{'='*50}")
        download_course(
            session=session,
            slug=c["slug"],
            output_dir=spec_dir,
            skip_videos=skip_videos,
            subtitles=subtitles,
            overwrite=overwrite,
            folder_prefix=prefix_num(idx, total),
        )
    # v2.3: specialization index, like Coursera's specialization page.
    _lines = [f"# {spec_info['name']}", "", "Courses in Coursera order:", ""]
    _html = [f"<!DOCTYPE html><html><head><meta charset='UTF-8'><title>{html.escape(spec_info['name'])}</title></head><body><h1>{html.escape(spec_info['name'])}</h1><ol>"]
    for idx, c in enumerate(spec_courses, 1):
        _folder = sanitize_filename(f"{prefix_num(idx, total)} - {c['name']}", max_len=dir_max)
        _lines.append(f"{idx}. [{c['name']}]({_folder}/index.html) — `{c['slug']}`")
        _html.append(f"<li><a href='{html.escape(_folder)}/index.html'>{html.escape(c['name'])}</a> ({html.escape(c['slug'])})</li>")
    _html.append("</ol></body></html>")
    (spec_dir / "README.md").write_text("\n".join(_lines) + "\n", encoding="utf-8")
    (spec_dir / "index.html").write_text("\n".join(_html), encoding="utf-8")
    log.success(f"Specialization complete (100.0% — {total}/{total} courses): {spec_dir}")
    return True


def download_all_courses(
    session: requests.Session,
    courses: list[dict],
    output_dir: Path,
    skip_videos: bool = False,
    subtitles: bool = True,
    overwrite: bool = False,
) -> None:
    """Download all enrolled courses with overall percentage tracking."""
    console = Console() if HAS_RICH else None
    total = len(courses)

    for idx, course in enumerate(courses, 1):
        pct = ((idx - 1) / total) * 100.0
        if not course["slug"]:
            log.warn(f"Skipping course with no slug: {course['name']}")
            continue

        if console:
            console.print()
            console.print(Panel(
                f"[bold white]Course {idx}/{total} ({pct:.1f}% overall): [cyan]{rich_escape(course['name'])}[/cyan]",
                expand=False,
                border_style="green",
            ))
        else:
            print(f"\n{'='*50}")
            print(f"  Course {idx}/{total} ({pct:.1f}% overall): {course['name']}")
            print(f"{'='*50}")

        download_course(
            session=session,
            slug=course["slug"],
            output_dir=output_dir,
            skip_videos=skip_videos,
            subtitles=subtitles,
            overwrite=overwrite,
        )

    log.success(f"All {total} courses downloaded (100.0%)! 🎉")


def interactive_download_specialization(session: requests.Session, output_dir: Path):
    """Option 3: Download a full specialization."""
    console = Console() if HAS_RICH else None

    if console:
        console.print()
        console.print(Panel(
            "[bold white]Enter the specialization slug from its Coursera URL.[/]\n\n"
            "[dim]Example:[/]\n"
            "  URL:  https://www.coursera.org/specializations/[bold cyan]deep-learning[/]\n"
            "  Slug: [bold cyan]deep-learning[/]",
            expand=False,
            border_style="cyan",
            padding=(1, 2),
        ))
        console.print()
    else:
        print()
        print("  Enter the specialization slug.")
        print("  Example: deep-learning")
        print()

    slug_input = prompt_input("Specialization slug (or full URL)")

    if not slug_input.strip():
        log.warn("No specialization slug entered.")
        return

    slug = slug_input.strip()
    url_match = re.search(r"coursera\.org/specializations?/([a-zA-Z0-9_-]+)", slug)
    if url_match:
        slug = url_match.group(1)
        log.info(f"Extracted slug from URL: {slug}")

    # Ask output directory
    custom_dir = clean_path_input(prompt_input(f"Output directory (press Enter for '{output_dir}')"))
    if custom_dir:
        output_dir = Path(custom_dir).expanduser().resolve()

    output_dir.mkdir(parents=True, exist_ok=True)

    download_specialization(
        session=session,
        spec_slug=slug,
        output_dir=output_dir,
        skip_videos=False,
        subtitles=True,
        overwrite=False,
    )


def interactive_download_all(session: requests.Session, output_dir: Path):
    """Option 4: Download ALL enrolled courses."""
    console = Console() if HAS_RICH else None

    log.info("Fetching your enrolled courses...")
    courses = get_enrolled_courses(session)

    if not courses:
        log.error("No enrolled courses found.")
        return

    if console:
        console.print()
        console.print(f"  [bold]Found [cyan]{len(courses)}[/cyan] enrolled courses.[/]")
        console.print(f"  [dim]This will download ALL of them. This may take a long time.[/]")
        console.print()
    else:
        print(f"\n  Found {len(courses)} enrolled courses.")
        print("  This will download ALL of them. This may take a long time.\n")

    confirm = prompt_choice("Proceed with downloading all courses?", ["y", "n"])
    if confirm != "y":
        log.info("Cancelled.")
        return

    # Ask output directory
    custom_dir = clean_path_input(prompt_input(f"Output directory (press Enter for '{output_dir}')"))
    if custom_dir:
        output_dir = Path(custom_dir).expanduser().resolve()

    output_dir.mkdir(parents=True, exist_ok=True)

    download_all_courses(
        session=session,
        courses=courses,
        output_dir=output_dir,
        skip_videos=False,
        subtitles=True,
        overwrite=False,
    )


# ─── CLI argument parser (for non-interactive / advanced usage) ───────────────


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="coursera-dl",
        description="📚 Modern Coursera Course Downloader — Interactive & CLI modes.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Interactive Mode (default — just run the script with no arguments):
  %(prog)s

CLI Mode (pass flags directly):
  %(prog)s --cauth "PASTE_CAUTH_HERE" --list
  %(prog)s --cauth "PASTE_CAUTH_HERE" --course machine-learning
  %(prog)s --cookies cookies.txt --course machine-learning -o ~/coursera
  %(prog)s --cauth "PASTE_CAUTH_HERE" --spec deep-learning
  %(prog)s --cauth "PASTE_CAUTH_HERE" --all
        """,
    )

    # Authentication
    auth = parser.add_argument_group("Authentication (optional in interactive mode)")
    auth.add_argument(
        "--cauth",
        metavar="TOKEN",
        help="CAUTH cookie value from your browser session",
    )
    auth.add_argument(
        "--cookies",
        metavar="FILE",
        help="Path to cookies.txt (Netscape format) or JSON cookies file",
    )

    # Actions
    actions = parser.add_argument_group("Actions (omit all for interactive mode)")
    actions.add_argument(
        "--list", "-l",
        action="store_true",
        dest="list_courses",
        help="List all enrolled courses",
    )
    actions.add_argument(
        "--course", "-c",
        metavar="SLUG",
        help="Download a specific course by its slug",
    )
    actions.add_argument(
        "--spec", "-s",
        metavar="SLUG",
        help="Download an entire specialization by its slug",
    )
    actions.add_argument(
        "--all", "-a",
        action="store_true",
        help="Download ALL enrolled courses",
    )
    actions.add_argument(
        "--verify",
        action="store_true",
        help="Verify already-downloaded courses in -o against _manifest.json (no auth, no download)",
    )

    # Options
    opts = parser.add_argument_group("Options")
    opts.add_argument(
        "-o", "--output",
        metavar="DIR",
        default="./coursera-downloads",
        help="Output directory (default: ./coursera-downloads)",
    )
    opts.add_argument(
        "--skip-videos",
        action="store_true",
        help="Skip video downloads (download readings/assets only)",
    )
    opts.add_argument(
        "--no-subtitles",
        action="store_true",
        help="Skip subtitle downloads",
    )
    opts.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing files instead of skipping",
    )
    opts.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Verbose output (show debug messages)",
    )
    opts.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {VERSION}",
    )

    return parser


# ─── Main ─────────────────────────────────────────────────────────────────────


def main():
    global log

    parser = build_parser()
    args = parser.parse_args()

    log = Logger(verbose=args.verbose)
    # v2.2: allow COURSERA_CAUTH env var so the cookie never appears in
    # shell history / process list.
    if not args.cauth:
        args.cauth = os.environ.get("COURSERA_CAUTH") or None
    has_cli_action = args.list_courses or args.course or args.spec or args.all or args.verify
    has_cli_auth = args.cauth or args.cookies

    if args.verify:
        out = Path(args.output).expanduser().resolve()
        if not out.exists():
            log.error(f"Output directory not found: {out}")
            sys.exit(1)
        # Find every downloaded course under -o, however it is nested:
        # -o may be the downloads root, a specialization folder (courses
        # one level deeper), or a single course folder itself. Previously
        # only direct children were checked and an empty / manifest-less
        # folder still printed "complete" with exit 0 — a false pass.
        course_dirs = sorted({p.parent for p in out.rglob("_manifest.json")})
        if not course_dirs:
            log.error(
                f"No downloaded courses found under {out} "
                "(no _manifest.json). Check the -o path points at your "
                "downloads folder, e.g. --verify -o ./coursera-downloads"
            )
            sys.exit(1)
        total_missing = 0
        unverifiable = 0
        for course_dir in course_dirs:
            res = verify_course(course_dir)
            label = course_dir.relative_to(out) if course_dir != out else course_dir.name
            if res.get("error"):
                unverifiable += 1
                print(f"  {label}: {res['error']}")
                continue
            total_missing += len(res["missing"])
            status = "OK" if not res["missing"] else f"MISSING {len(res['missing'])}"
            print(f"  {label}: {res['ok']}/{res['total']} items OK — {status}")
            for m in res["missing"]:
                _why = (m.get("reason") if m.get("status") in ("failed", "skipped")
                        else "file missing or empty")
                print(f"      ✖ {m.get('module','?')} / {m.get('lesson','?')} / {m.get('name','?')} [{m.get('type','?')}] — {_why}")
        if total_missing:
            print(f"\n{total_missing} item(s) missing or incomplete — see _missing.txt in the course folder; re-run the same download command to retry them.")
            sys.exit(1)
        if unverifiable:
            print(f"\n{unverifiable} course(s) could not be verified — see above.")
            sys.exit(1)
        print(f"\nAll {len(course_dirs)} verified course(s) are complete.")
        sys.exit(0)

    # ═══════════════════════════════════════════════════════════════════════
    #  INTERACTIVE MODE — no flags given, or no action given
    # ═══════════════════════════════════════════════════════════════════════
    if not has_cli_action:
        clear_screen()
        print_banner()

        # Authentication
        if has_cli_auth:
            log.info("Setting up authenticated session...")
            session = build_session(cauth=args.cauth, cookies_file=args.cookies)
            verify_auth(session)
        else:
            session = interactive_auth_prompt()

        output_dir = Path(args.output).expanduser().resolve()
        output_dir.mkdir(parents=True, exist_ok=True)

        # Main menu loop
        try:
            interactive_main_menu(session, output_dir)
        except KeyboardInterrupt:
            print()
            log.success("Interrupted. Goodbye! 👋")
            sys.exit(0)

    # ═══════════════════════════════════════════════════════════════════════
    #  CLI MODE — flags provided
    # ═══════════════════════════════════════════════════════════════════════
    else:
        print_banner()

        if not has_cli_auth:
            parser.error("Authentication required: set COURSERA_CAUTH, or use --cauth or --cookies")

        log.info("Setting up authenticated session...")
        session = build_session(cauth=args.cauth, cookies_file=args.cookies)
        verify_auth(session)

        output_dir = Path(args.output).expanduser().resolve()
        output_dir.mkdir(parents=True, exist_ok=True)

        if args.list_courses:
            courses = get_enrolled_courses(session)
            display_enrolled_courses(courses)

        elif args.course:
            download_course(
                session=session,
                slug=args.course,
                output_dir=output_dir,
                skip_videos=args.skip_videos,
                subtitles=not args.no_subtitles,
                overwrite=args.overwrite,
            )

        elif args.spec:
            if not download_specialization(
                session=session,
                spec_slug=args.spec,
                output_dir=output_dir,
                skip_videos=args.skip_videos,
                subtitles=not args.no_subtitles,
                overwrite=args.overwrite,
            ):
                sys.exit(1)

        elif args.all:
            courses = get_enrolled_courses(session)
            if not courses:
                log.error("No enrolled courses found.")
                sys.exit(1)

            log.info(f"Downloading all {len(courses)} enrolled courses...")
            download_all_courses(
                session=session,
                courses=courses,
                output_dir=output_dir,
                skip_videos=args.skip_videos,
                subtitles=not args.no_subtitles,
                overwrite=args.overwrite,
            )

        log.success("All done! 🎉")


if __name__ == "__main__":
    main()
