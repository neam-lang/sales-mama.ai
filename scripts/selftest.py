"""End-to-end self-test for the Sales Mama scripts, on the fictional demo dataset.

What it does (never touches your real repo):
1. Copies the repo into a temp folder (no .git, no generated files, and none
   of the real wiki/, raw/, reps/ or log/ files), runs `git init` there with
   a test identity and installs examples/demo/ into place.
2. Runs the scripts as subprocesses and checks the results:
   frontmatter helpers, guard cases, lint (clean + broken), find --owner me,
   build_index, build_books, session_start (rep, manager, unknown user),
   sync (commit only, push to a bare remote, conflict handling),
   sync_skills (drift detection and repair), ingest (CRM export -> 50
   accounts, dedupe, contract dates, owner kept), score (deterministic parts,
   ownership, hot flag), recommend (owned / size / decay / negative / ties),
   eval (pass + planted failures, golden recommendation match), draft_check
   (owner, suppression, entities, contract timing, send window), classify_reply,
   suppress (unsubscribe -> suppression.csv -> draft refused), claim (rules,
   assign/release/reassign, two clones racing for the same accounts -> zero
   double claims) and allocate (constraints, continuity, approve).
3. Prints a PASS/FAIL table and exits 1 if anything failed.

"Today" is fixed to 2026-11-03 (env MAMA_TODAY) so the demo numbers are stable.

    python3 scripts/selftest.py
    python3 scripts/selftest.py --keep      # keep the temp folder for inspection
    python3 scripts/selftest.py -v          # show output of failing steps
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import mama_common as mc  # noqa: E402

TODAY = "2026-11-03"
GIT_ID = {"name": "Mama Selftest", "email": "selftest@example.com"}
DATA_DIRS = ("wiki", "raw", "reps", "log")  # real data here is never copied
MEI, ARUN, GRACE = "mei@example.com", "arun@example.com", "grace@example.com"


class Runner:
    def __init__(self, root: Path, verbose: bool):
        self.root = root
        self.verbose = verbose
        self.results: list[tuple[str, bool, str]] = []

    def env(self, email: str | None = None, **extra) -> dict:
        e = dict(os.environ)
        for k in ("MAMA_USER_EMAIL", "MAMA_ROOT", "MAMA_TODAY", "GIT_DIR", "GIT_WORK_TREE",
                  "GIT_INDEX_FILE"):
            e.pop(k, None)
        e["MAMA_ROOT"] = str(self.root)
        e["MAMA_TODAY"] = TODAY
        e["PYTHONDONTWRITEBYTECODE"] = "1"
        e["PYTHONIOENCODING"] = "utf-8"
        if email:
            e["MAMA_USER_EMAIL"] = email
        e.update(extra)
        return e

    def py(self, script: str, *args: str, email: str | None = None, stdin: str | None = None,
           cwd: Path | None = None) -> tuple[int, str, str]:
        proc = subprocess.run(
            [sys.executable, str(self.root / "scripts" / script), *args],
            cwd=str(cwd or self.root), input=stdin, capture_output=True, text=True,
            encoding="utf-8", errors="replace", env=self.env(email), timeout=300)
        return proc.returncode, proc.stdout, proc.stderr

    def git(self, *args: str, cwd: Path | None = None) -> tuple[int, str, str]:
        return mc.run_git(list(args), cwd=cwd or self.root, timeout=120)

    def record(self, name: str, ok: bool, detail: str = "", output: str = "") -> bool:
        self.results.append((name, ok, detail))
        if not ok and self.verbose and output:
            print(f"--- output of failing step: {name}\n{output.strip()[:3000]}\n---")
        return ok


# ----------------------------------------------------------------------------
# Setup
# ----------------------------------------------------------------------------
def _ignore(src_root: Path):
    def ignore(dirpath: str, names: list[str]) -> set[str]:
        rel = Path(dirpath).resolve().relative_to(src_root).as_posix()
        skip = {n for n in names if n in (".git", "__pycache__", ".DS_Store") or n.endswith(".pyc")}
        top = rel.split("/")[0] if rel != "." else ""
        if top in DATA_DIRS:
            # keep the folder tree and .gitkeep files, drop real data
            skip |= {n for n in names if not (Path(dirpath) / n).is_dir() and n != ".gitkeep"}
            if rel == "wiki":
                skip |= {"books"}
        if rel == "runner":
            skip |= {"logs"}
        if rel == "company-check":
            skip |= {"data", "reports", "evidence", "leads"}  # local index and real outputs never enter the test copy
        if rel == ".claude":
            skip |= {"settings.local.json"}
        if rel == "voice":
            skip |= {"build", "data"}  # rendered audio and phone-check / campaign data stay local
        return skip
    return ignore


def _rmtree(path: Path) -> None:
    def onerror(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except Exception:  # noqa: BLE001
            pass
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=lambda f, p, e: onerror(f, p, e))
    else:
        shutil.rmtree(path, onerror=onerror)


def setup(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, ignore=_ignore(src.resolve()))
    demo = src / "examples" / "demo"
    if not demo.is_dir():
        raise RuntimeError("examples/demo/ is missing")
    for item in demo.rglob("*"):
        if item.is_file():
            target = dst / item.relative_to(demo)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(item, target)
    headers = {
        "wiki/log.md": "# Sales Mama log\n",
        "wiki/suppression.csv": "value,type,reason,added_by,added_on\n",
        "log/touches.csv": ",".join(mc.TOUCH_FIELDS) + "\n",
        "log/signals.csv": "ts,source,source_type,url,snapshot,company_text,account,match_conf,"
                           "signal,status,run\n",
        "log/review.csv": "ts,signal_row,company_text,candidates,decision,decided_by,decided_on\n",
    }
    for rel, text in headers.items():
        p = dst / rel
        if not p.is_file():
            mc.write_text(p, text)
    # Manager-queue fixtures: one undecided review row, one pending proposal, one brief.
    with open(dst / "log" / "review.csv", "a", encoding="utf-8", newline="") as fh:
        fh.write("2026-11-03 02:10,7,Harbour Light Food Services,harbourlight-foods:0.82,,,\n")
    mc.write_text(dst / "log" / "allocation" / f"{TODAY}.md",
                  "# Allocation proposal (demo)\n\n- peacock-parcel-co -> arun\n")
    mc.write_text(dst / "log" / "briefs" / f"{TODAY}-manager.md", "# Manager brief (demo)\n")
    # Generated / local files must never be committed by sync.
    gi = dst / ".gitignore"
    if not gi.is_file():
        mc.write_text(gi, "wiki/index.md\nwiki/books/\nrunner/logs/\n__pycache__/\n*.pyc\n")
    # Golden accounts belong to the real repo, not the demo; t_eval plants its own.
    for g in (dst / "evals" / "golden_accounts").glob("*.md"):
        if not g.name.startswith("_"):
            g.unlink()
    # Install the skills mirror so lint's mirror check reflects the demo, not the real repo.
    subprocess.run([sys.executable, str(dst / "scripts" / "sync_skills.py")], cwd=str(dst),
                   capture_output=True, env={**os.environ, "MAMA_ROOT": str(dst)}, timeout=120)
    git_init(dst)


def git_init(path: Path, bare: bool = False) -> None:
    mc.run_git(["init", "-q", *(["--bare"] if bare else [])], cwd=path)
    mc.run_git(["symbolic-ref", "HEAD", "refs/heads/main"], cwd=path)
    if bare:
        return
    for k, v in (("user.name", GIT_ID["name"]), ("user.email", GIT_ID["email"]),
                 ("commit.gpgsign", "false"), ("core.autocrlf", "false"),
                 ("pull.rebase", "true")):
        mc.run_git(["config", k, v], cwd=path)


# ----------------------------------------------------------------------------
# Tests
# ----------------------------------------------------------------------------
def t_frontmatter(r: Runner) -> None:
    p = r.root / "scratch-fm.md"
    body = "# Title\n\n## Section\ntext with --- dashes\n\n---\nnot frontmatter\n"
    text = "---\ntype: account   # keep me\nid: x\nsignals: [a]\nowner:\n---\n" + body
    mc.write_text(p, text)
    page = mc.read_page(p, r.root)
    ok = page is not None and page.meta == {"type": "account", "id": "x", "signals": ["a"],
                                            "owner": None} and page.body == body
    mc.update_frontmatter(p, {"owner": "mei", "stage": "new"})
    after = mc.read_text(p)
    page2 = mc.read_page(p, r.root)
    ok = ok and page2.body == body and page2.meta.get("owner") == "mei" \
        and page2.meta.get("stage") == "new" and "# keep me" in after
    mc.write_page(p, {"type": "contact", "id": "y"}, body)
    page3 = mc.read_page(p, r.root)
    ok = ok and page3.body == body and page3.meta == {"type": "contact", "id": "y"}
    p.unlink()
    r.record("mama_common: frontmatter keeps body", ok)
    r.record("mama_common: slugify / legal_slug",
             mc.slugify("Café & Co. (S)") == "cafe-and-co-s"
             and mc.legal_slug("Harbourlight Foods Pte Ltd") == "harbourlight-foods"
             and mc.legal_slug("Seri Kasih Catering Sdn Bhd", "MY", {"seri-kasih-catering"})
             == "seri-kasih-catering-my")
    code, out, err = mc.run_git(["definitely-not-a-git-command"], cwd=r.root)
    r.record("mama_common: run_git never raises", code != 0 and isinstance(err, str))


def guard_case(r: Runner, name: str, expect: int, email: str | None, payload: dict | str,
               cwd: Path | None = None) -> None:
    stdin = payload if isinstance(payload, str) else json.dumps(payload)
    code, out, err = r.py("guard.py", email=email, stdin=stdin, cwd=cwd)
    reason_ok = (expect != 2) or bool(err.strip())
    r.record(f"guard: {name}", code == expect and reason_ok, f"exit {code}, want {expect}",
             err + out)


def w(path: str, content: str = "x\n") -> dict:
    return {"tool_name": "Write", "tool_input": {"file_path": path, "content": content}}


def e(path: str, old: str = "a", new: str = "b") -> dict:
    return {"tool_name": "Edit", "tool_input": {"file_path": path, "old_string": old,
                                                "new_string": new}}


def t_guard(r: Runner) -> None:
    root = r.root
    guard_case(r, "rep writes knowledge/x.md -> 2", 2, MEI, w("knowledge/x.md"))
    guard_case(r, "manager writes knowledge/x.md -> 0", 0, GRACE, w("knowledge/x.md"))
    guard_case(r, "rep edits scripts/ (abs path) -> 2", 2, MEI,
               e(str(root / "scripts" / "lint.py")))
    guard_case(r, "rep edits CLAUDE.md via MultiEdit -> 2", 2, ARUN,
               {"tool_name": "MultiEdit", "tool_input": {"file_path": "CLAUDE.md",
                                                         "edits": [{"old_string": "a",
                                                                    "new_string": "b"}]}})
    guard_case(r, "rep writes .claude\\settings.json (backslashes) -> 2", 2, MEI,
               w(".claude\\settings.json"))
    guard_case(r, "unknown user writes AGENTS.md -> 2", 2, "nobody@example.com", w("AGENTS.md"))
    raw_existing = "raw/research/harbourlight-foods/2026-10-20-site.md"
    guard_case(r, "rep edits existing raw file -> 2", 2, MEI, e(raw_existing))
    guard_case(r, "manager edits existing raw file -> 2", 2, GRACE, e(raw_existing))
    guard_case(r, "rep creates new raw file -> 0", 0, MEI,
               w("raw/notes/2026-11-03-harbourlight-foods-call.md"))
    guard_case(r, "rep edits another rep's account -> 2", 2, MEI,
               e("wiki/accounts/seri-kasih-catering.md"))
    guard_case(r, "rep edits own account -> 0", 0, MEI, e("wiki/accounts/harbourlight-foods.md"))
    guard_case(r, "rep edits pool account -> 0", 0, MEI, e("wiki/accounts/lantern-lane-bakery.md"))
    guard_case(r, "manager edits any account -> 0", 0, GRACE,
               e("wiki/accounts/seri-kasih-catering.md"))
    guard_case(r, "rep edits own reps file -> 0", 0, MEI, e("reps/mei.md", "tone:", "tone: x"))
    guard_case(r, "rep edits another rep's file -> 2", 2, MEI, e("reps/arun.md"))
    guard_case(r, "rep sets role: manager on self -> 2", 2, MEI,
               e("reps/mei.md", "role: rep", "role: manager"))
    guard_case(r, "new user creates reps/<id>.md role: rep -> 0", 0, "newbie@example.com",
               w("reps/newbie.md", "---\ntype: rep\nid: newbie\nemail: newbie@example.com\n"
                                   "role: rep\n---\n# Newbie\n"))
    guard_case(r, "new user creates reps file role: manager -> 2", 2, "newbie@example.com",
               w("reps/newbie.md", "---\ntype: rep\nid: newbie\nrole: manager\n---\n"))
    guard_case(r, "path outside repo -> 0", 0, MEI,
               w(str(Path(tempfile.gettempdir()) / "mama-outside.md")))
    guard_case(r, "malformed JSON -> 0 (fail open)", 0, MEI, "{not json")
    guard_case(r, "non-write tool -> 0", 0, MEI,
               {"tool_name": "Read", "tool_input": {"file_path": "knowledge/x.md"}})
    guard_case(r, "rep writes .env -> 2 (secrets)", 2, MEI, w(".env", "X=1\n"))
    guard_case(r, "manager writes gmail.json -> 2 (secrets)", 2, GRACE, w("notes/gmail.json", "{}"))
    guard_case(r, "manager writes text with an access token -> 2", 2, GRACE,
               w("wiki/notes.md", "token ya29." + "a" * 40 + "\n"))
    guard_case(r, "relative path with hook cwd -> 2", 2, MEI,
               {"tool_name": "Write", "cwd": str(root / "knowledge"),
                "tool_input": {"file_path": "y.md", "content": "x"}})

    # Bootstrap: no rep files -> everything allowed.
    reps = root / "reps"
    hold = root / "reps-hold"
    reps.rename(hold)
    try:
        reps.mkdir()
        guard_case(r, "bootstrap (empty reps/) rep writes knowledge -> 0", 0, MEI,
                   w("knowledge/x.md"))
    finally:
        shutil.rmtree(reps)
        hold.rename(reps)


def t_lint(r: Runner) -> None:
    code, out, err = r.py("lint.py")
    r.record("lint: demo exits 0", code == 0, f"exit {code}", out + err)
    code, out, err = r.py("lint.py", "--json")
    try:
        data = json.loads(out)
        ok = code == 0 and data["errors"] == 0 and isinstance(data["items"], list)
    except Exception:  # noqa: BLE001
        ok = False
    r.record("lint: --json is valid", ok, f"exit {code}", out + err)

    acc = r.root / "wiki" / "accounts" / "peacock-parcel-co.md"
    original = mc.read_text(acc)
    mc.write_text(acc, original.replace("reg_id: UDYAM-KA-03-0001234", "reg_id: UDYAM-KA-3-1234")
                  .replace("market: IN ", "market:    "))
    bad_signal = r.root / "wiki" / "accounts" / "lumen-logistics.md"
    sig_orig = mc.read_text(bad_signal)
    mc.write_text(bad_signal, sig_orig.replace(
        "## Pains & hypotheses", "- hiring_ops_it — saw a job post, no link\n## Pains & hypotheses", 1))
    try:
        code, out, err = r.py("lint.py", "--json")
        try:
            data = json.loads(out)
            checks = {(i["check"], i["path"]) for i in data["items"] if i["level"] == "error"}
        except Exception:  # noqa: BLE001
            checks = set()
        ok = code == 1 and ("registry", "wiki/accounts/peacock-parcel-co.md") in checks \
            and ("market", "wiki/accounts/peacock-parcel-co.md") in checks \
            and ("signals", "wiki/accounts/lumen-logistics.md") in checks
        r.record("lint: bad reg_id / no market / unsourced signal -> 1", ok, f"exit {code}",
                 out + err)
    finally:
        mc.write_text(acc, original)
        mc.write_text(bad_signal, sig_orig)

    # Registry formats, directly.
    import lint
    good = {"uen": ["201912345K", "53312345A"], "ssm": ["202301012345"],
            "cin": ["U63090KA2019PTC123456"], "llpin": ["AAB-1234"],
            "gstin": ["29ABCDE1234F1Z5"], "udyam": ["UDYAM-KA-03-0001234"]}
    bad = {"uen": ["2019123456", "12345A"], "ssm": ["20230101234"], "cin": ["U63090KA2019PTC12345"],
           "llpin": ["AB-1234", "AAB1234"], "gstin": ["29ABCDE1234F1Z"], "udyam": ["UDYAM-KA-3-1234"]}
    ok = all(lint.REG_PATTERNS[k][0].match(v) for k, vs in good.items() for v in vs) and \
        not any(lint.REG_PATTERNS[k][0].match(v) for k, vs in bad.items() for v in vs)
    r.record("lint: registry-ID formats", ok)


def t_lint_secrets(r: Runner) -> None:
    leak = r.root / "wiki" / "leak-note.md"
    mc.write_text(leak, "pasted by mistake: ya29." + "b" * 40 + "\n")
    try:
        code, out, err = r.py("lint.py", "--json")
        items = [i for i in _json(out).get("items", []) if i.get("check") == "secrets"]
        r.record("lint: a token in the repo -> secrets error", code == 1 and len(items) == 1, out[-500:])
    finally:
        leak.unlink()


def t_find(r: Runner) -> None:
    code, out, err = r.py("find.py", "--owner", "me", "--json", email=MEI)
    try:
        ids = {row["id"] for row in json.loads(out)}
    except Exception:  # noqa: BLE001
        ids = set()
    r.record("find: --owner me returns only own accounts",
             code == 0 and ids == {"harbourlight-foods", "nimbus-clinics"}, f"got {sorted(ids)}",
             out + err)
    code, out, err = r.py("find.py", "--owner", "none", "--tier", "B", "--market", "IN", "--json")
    try:
        ids = [row["id"] for row in json.loads(out)]
    except Exception:  # noqa: BLE001
        ids = []
    r.record("find: --owner none --tier B --market IN", ids == ["peacock-parcel-co"], str(ids),
             out + err)
    code, out, err = r.py("find.py", "--signal", "contract_win", "--due-before", TODAY, "--json")
    try:
        ids = [row["id"] for row in json.loads(out)]
    except Exception:  # noqa: BLE001
        ids = []
    r.record("find: --signal + --due-before", ids == ["harbourlight-foods"], str(ids), out + err)
    code, out, err = r.py("find.py", "--hot", "--json")
    try:
        ids = sorted(row["id"] for row in json.loads(out))
    except Exception:  # noqa: BLE001
        ids = []
    r.record("find: --hot (risk flag or tier A scored today)",
             ids == ["harbourlight-foods", "seri-kasih-catering"], str(ids), out + err)
    code, out, err = r.py("find.py", "--type", "contact", "--text", "BUSINESS NUMBER FOR WhatsApp")
    r.record("find: --type contact --text (table)",
             code == 0 and "farid-rahman-seri-kasih-catering" in out and "(1 match)" in out,
             f"exit {code}", out + err)


def t_index(r: Runner) -> None:
    code, out, err = r.py("build_index.py")
    p = r.root / "wiki" / "index.md"
    text = mc.read_text(p) if p.is_file() else ""
    ok = code == 0 and "Accounts: **6**" in text and "Contacts: **2**" in text \
        and "### mei" in text and "### (pool)" in text \
        and "[[accounts/harbourlight-foods]] Harbourlight Foods Pte Ltd · SG · tier A · meeting · due 2026-11-03" in text \
        and "already-have-provider" in text and "| objection | draft | 1 |" in text
    r.record("build_index: wiki/index.md", ok, f"exit {code}", out + err + text[:1500])


def t_books(r: Runner) -> None:
    code, out, err = r.py("build_books.py")
    books = r.root / "wiki" / "books"
    mei = mc.read_text(books / "mei.md") if (books / "mei.md").is_file() else ""
    arun = mc.read_text(books / "arun.md") if (books / "arun.md").is_file() else ""
    team = mc.read_text(books / "team.md") if (books / "team.md").is_file() else ""
    r.record("build_books: files exist", code == 0 and bool(mei and arun and team)
             and (books / "grace.md").is_file(), f"exit {code}", out + err)
    r.record("build_books: mei numbers",
             "Active accounts: **2 / 40**" in mei and "Meetings this month: **1 / 8**" in mei
             and "**1 replies / 2 sent**" in mei and "## Today — due actions (2)" in mei
             and "## Hot (1)" in mei and "## At risk (1)" in mei and "contract_ending_no_plan" in mei
             and mei.index("harbourlight-foods") < mei.index("nimbus-clinics")
             and "Prep the call brief" in mei, "", mei)
    r.record("build_books: arun numbers",
             "Active accounts: **2 / 50**" in arun and "Meetings this month: **0 / 6**" in arun
             and "**1 replies / 1 sent**" in arun and "## Today — due actions (1)" in arun
             and "## Hot (1)" in arun and "## VAM pre-drafts waiting (1)" in arun, "", arun)
    r.record("build_books: team table + pool",
             "Pool (unowned, active): 2" in team and "A 0 · B 1 · C 1" in team
             and "| 2 / 40 | 1 | 1 | 0 | 2 | 1 | 1 / 8 | 2 | 1 |" in team
             and "Review queue: 1 undecided" in team, "", team)
    mj = _json(mc.read_text(books / "mei.json")) if (books / "mei.json").is_file() else {}
    tj = _json(mc.read_text(books / "team.json")) if (books / "team.json").is_file() else {}
    due = [x.get("account") for x in mj.get("due") or []]
    ok = mj.get("rep") == "mei" and mj.get("active") == 2 and mj.get("capacity") == 40 \
        and mj.get("meetings") == 1 and mj.get("target") == 8 and mj.get("replies_7") == 1 \
        and mj.get("sent_7") == 2 and due[:1] == ["harbourlight-foods"] and len(due) == 2 \
        and len(mj.get("hot") or []) == 1 and len(mj.get("at_risk") or []) == 1 \
        and "contract_ending_no_plan" in json.dumps(mj.get("at_risk"))
    r.record("build_books: rep book as JSON data", ok, json.dumps(mj)[:300])
    pool = tj.get("pool") or {}
    row = next((x for x in tj.get("reps") or [] if x.get("rep") == "mei"), {})
    ok = pool.get("count") == 2 and pool.get("tiers") == {"A": 0, "B": 1, "C": 1} and tj.get("review_open") == 1 \
        and row.get("active") == 2 and row.get("capacity") == 40 and row.get("due") == 2 and row.get("at_risk") == 1
    r.record("build_books: team book as JSON data", ok, json.dumps(tj)[:300])


PRESENTATION = ("<svg", "<html", "<!doctype", "<table", "<div", "```mama-card", "```a2ui")
PARSES_ONLY = {"eval.py": {"```a2ui"}}  # eval reads the skills' a2ui examples to check them; it never emits one


def t_no_presentation(r: Runner) -> None:
    """Scripts are tools: they compute and write data, never HTML, SVG or UI blocks (ADR-0009)."""
    bad = []
    for p in sorted((r.root / "scripts").glob("*.py")):
        if p.name == "selftest.py":
            continue
        low = mc.read_text(p).lower()
        bad += [f"{p.name}: {s}" for s in PRESENTATION if s in low and s not in PARSES_ONLY.get(p.name, set())]
    r.record("scripts: no presentation code (HTML, SVG, UI blocks)", not bad, ", ".join(bad))


def t_session(r: Runner) -> None:
    code, out, err = r.py("session_start.py", email=MEI)
    r.record("session_start: rep exit 0 + queue",
             code == 0 and "Sales Mama ready" in out and "Due or overdue (2)" in out
             and "Quota left today: 15 / 15" in out and "VAM pre-drafts waiting (1)" in out,
             f"exit {code}", out + err)
    code, out, err = r.py("session_start.py", email=ARUN)
    r.record("session_start: quota counts today's drafts",
             code == 0 and "Quota left today: 11 / 12" in out, f"exit {code}", out + err)
    code, out, err = r.py("session_start.py", email=GRACE)
    r.record("session_start: manager queue",
             code == 0 and "Manager queue" in out and "Allocation proposals pending: 1" in out
             and "Review queue: 1 undecided" in out
             and f"Latest brief: log/briefs/{TODAY}-manager.md" in out, f"exit {code}", out + err)
    code, out, err = r.py("session_start.py", email="stranger@example.com")
    r.record("session_start: unknown user -> Run mama-setup",
             code == 0 and "Run mama-setup" in out, f"exit {code}", out + err)
    code, out, err = r.py("session_start.py", "--bogus-flag", email=MEI)
    r.record("session_start: bad args still exit 0", code == 0, f"exit {code}", out + err)
    r.record("session_start: rebuilt index and books",
             (r.root / "wiki" / "index.md").is_file() and (r.root / "wiki" / "books" / "team.md").is_file())


def t_sync(r: Runner) -> None:
    root = r.root
    r.git("add", "-A")
    code, out, err = r.git("commit", "-q", "-m", "chore: bootstrap Sales Mama (selftest)")
    if not r.record("sync: initial commit for test", code == 0, err.strip()[:80], out + err):
        return
    mc.write_text(root / "wiki" / "log.md",
                  mc.read_text(root / "wiki" / "log.md") + "- [2026-11-03 09:00] research | mei | harbourlight-foods | selftest\n")
    mc.write_text(root / "raw" / "notes" / "2026-11-03-selftest.md", "# selftest note\n")
    mc.write_text(root / "knowledge" / "selftest.md", "must not be committed by sync\n")
    _, head_before, _ = r.git("rev-parse", "HEAD")
    code, out, err = r.py("sync.py", email=MEI)
    _, head_after, _ = r.git("rev-parse", "HEAD")
    _, subject, _ = r.git("log", "-1", "--format=%s")
    _, files, _ = r.git("show", "--name-only", "--format=", "HEAD")
    _, status, _ = r.git("status", "--porcelain")
    ok = code == 0 and head_before != head_after and subject.startswith("mama(mei): ") \
        and "wiki/log.md" in files and "raw/notes/2026-11-03-selftest.md" in files \
        and "knowledge/selftest.md" not in files and "wiki/index.md" not in files \
        and "wiki/books" not in files and "knowledge/selftest.md" in status \
        and "no git remote" in out
    r.record("sync: commits only wiki/raw/log/reps (no remote)", ok,
             subject.strip()[:60], out + err + files + status)
    (root / "knowledge" / "selftest.md").unlink()
    code, out, err = r.py("sync.py", "--quiet", email=MEI)
    r.record("sync: nothing to do -> exit 0, quiet", code == 0 and out.strip() == "",
             f"exit {code}", out + err)

    # With a remote: push, then a conflicting teammate change.
    tmp = root.parent
    remote = tmp / "remote.git"
    remote.mkdir()
    git_init(remote, bare=True)
    r.git("remote", "add", "origin", str(remote))
    code, out, err = r.py("sync.py", email=MEI)
    _, rhead, _ = r.git("rev-parse", "main", cwd=remote)
    _, lhead, _ = r.git("rev-parse", "HEAD")
    r.record("sync: first push sets upstream", code == 0 and rhead.strip() == lhead.strip()
             and bool(mc.git_upstream(root)), f"exit {code}", out + err)

    other = tmp / "teammate"
    mc.run_git(["clone", "-q", str(remote), str(other)], cwd=tmp)
    for k, v in (("user.name", "Teammate"), ("user.email", "arun@example.com"),
                 ("commit.gpgsign", "false")):
        mc.run_git(["config", k, v], cwd=other)
    target = "wiki/accounts/lantern-lane-bakery.md"
    t_other = other / target
    mc.write_text(t_other, mc.read_text(t_other).replace("employees: 12", "employees: 14"))
    mc.run_git(["commit", "-qam", "mama(arun): teammate edit"], cwd=other)
    mc.run_git(["push", "-q"], cwd=other)

    # Non-conflicting local change -> rebase + push works.
    mc.write_text(root / "raw" / "notes" / "2026-11-03-second.md", "# second\n")
    code, out, err = r.py("sync.py", email=MEI)
    _, rhead, _ = r.git("rev-parse", "main", cwd=remote)
    _, lhead, _ = r.git("rev-parse", "HEAD")
    r.record("sync: pull --rebase then push", code == 0 and rhead.strip() == lhead.strip()
             and "employees: 14" in mc.read_text(root / target), f"exit {code}", out + err)

    # Conflict: both change the same line.
    mc.run_git(["pull", "-q", "--rebase"], cwd=other)
    mc.write_text(t_other, mc.read_text(t_other).replace("employees: 14", "employees: 20"))
    mc.run_git(["commit", "-qam", "mama(arun): conflicting edit"], cwd=other)
    mc.run_git(["push", "-q"], cwd=other)
    t_local = root / target
    mc.write_text(t_local, mc.read_text(t_local).replace("employees: 14", "employees: 99"))
    code, out, err = r.py("sync.py", email=MEI)
    _, subject, _ = r.git("log", "-1", "--format=%s")
    _, rhead, _ = r.git("rev-parse", "main", cwd=remote)
    ok = code == 0 and "Sync conflict" in out and not mc.rebase_in_progress(root) \
        and subject.startswith("mama(mei): ") and "employees: 99" in mc.read_text(t_local) \
        and "employees: 20" in mc.read_text(t_other) and target in out
    _, remote_file, _ = r.git("show", f"main:{target}", cwd=remote)
    ok = ok and "employees: 20" in remote_file
    r.record("sync: conflict aborts rebase, keeps local commit, never forces", ok,
             f"exit {code}", out + err)


def t_skills(r: Runner) -> None:
    code, out, err = r.py("sync_skills.py", "--check")
    r.record("sync_skills: --check clean -> 0", code == 0, f"exit {code}", out + err)
    src = r.root / ".agents" / "skills" / "zz-selftest" / "SKILL.md"
    stale = r.root / ".claude" / "skills" / "zz-stale" / "SKILL.md"
    mc.write_text(src, "---\nname: zz-selftest\ndescription: test\n---\nbody\n")
    mc.write_text(stale, "stale\n")
    code, out, err = r.py("sync_skills.py", "--check")
    r.record("sync_skills: --check drift -> 1", code == 1 and "zz-selftest" in out
             and "zz-stale" in out, f"exit {code}", out + err)
    code, out, err = r.py("lint.py")
    r.record("lint: skills drift is an error", code == 1 and "[skills]" in out, f"exit {code}",
             out + err)
    code, out, err = r.py("sync_skills.py")
    mirror = r.root / ".claude" / "skills" / "zz-selftest" / "SKILL.md"
    ok = code == 0 and mirror.is_file() and not mirror.is_symlink() and not stale.exists() \
        and not stale.parent.exists()
    code2, out2, err2 = r.py("sync_skills.py", "--check")
    r.record("sync_skills: copy + prune, then --check -> 0", ok and code2 == 0,
             f"exit {code}/{code2}", out + err + out2 + err2)
    shutil.rmtree(src.parent)
    r.py("sync_skills.py")


EXPORT = "raw/crm/2026-11-01-demo-export-50.csv"


def _json(out: str) -> dict:
    try:
        return json.loads(out)
    except Exception:  # noqa: BLE001
        return {}


def t_ingest(r: Runner) -> None:
    accounts = r.root / "wiki" / "accounts"
    raw = r.root / EXPORT
    raw_before = raw.read_bytes()
    signals_before = mc.read_text(r.root / "log" / "signals.csv")
    nimbus = accounts / "nimbus-clinics.md"
    nimbus_before = mc.read_text(nimbus)

    code, out, err = r.py("ingest.py", "crm", EXPORT, email=MEI)
    r.record("ingest: rep is refused -> 1", code == 1 and "manager only" in out, f"exit {code}",
             out + err)

    code, out, err = r.py("ingest.py", "crm", EXPORT, "--dry-run", "--json", email=GRACE)
    d = _json(out)
    ok = code == 0 and d.get("dry_run") is True and len(d.get("new", [])) == 47 \
        and len(list(accounts.glob("*.md"))) == 6 and mc.read_text(nimbus) == nimbus_before
    r.record("ingest: --dry-run writes nothing", ok, f"exit {code}", out + err)

    code, out, err = r.py("ingest.py", "crm", EXPORT, "--json", email=GRACE)
    d = _json(out)
    counts = {k: len(d.get(k, [])) for k in ("new", "updated", "duplicates", "skipped",
                                              "contract_ending")}
    want = {"new": 47, "updated": 3, "duplicates": 1, "skipped": 1, "contract_ending": 9}
    r.record("ingest: 52 rows -> 47 new, 3 updated, 1 dup, 1 skipped", code == 0 and counts == want,
             f"exit {code}, {counts}", out + err)

    pages = [mc.read_page(p, r.root) for p in sorted(accounts.glob("*.md"))]
    cited = [p for p in pages if EXPORT in p.body]
    r.record("ingest: 50 accounts cite the export (gate)", len(pages) == 53 and len(cited) == 50,
             f"{len(pages)} pages, {len(cited)} cite it")

    with_end = sum(1 for row in mc.read_csv(raw)[:-2] if row.get("Contract End"))
    mapped = sum(1 for p in cited if p.meta.get("contract_end"))
    by_id = {p.id: p.meta for p in pages}
    ok = with_end == 38 and mapped == with_end \
        and str(by_id["copperleaf-retail"].get("contract_end")) == "2027-03-31" \
        and str(by_id["nimbus-clinics"].get("contract_end")) == "2026-12-31"
    r.record("ingest: contract dates mapped (ISO and DD/MM/YYYY)", ok, f"{mapped}/{with_end}")

    n = by_id["nimbus-clinics"]
    ok = n.get("owner") == "mei" and n.get("stage") == "contacted" \
        and n.get("next_action") == "Send follow-up 1" and n.get("name") == "Nimbus Clinics Pte Ltd" \
        and n.get("employees") == 42 and n.get("products_owned") == ["cloud-phone"]
    r.record("ingest: owner/stage/next_action kept on update", ok, str({k: n.get(k) for k in
             ("owner", "stage", "next_action", "name", "employees")}))

    lh = by_id["lotus-learning-hub"]
    bb = by_id["bluefin-bistro"]
    ok = not lh.get("reg_id") and not lh.get("reg_type") and bb.get("employees") != 999 \
        and bb.get("source") == "crm" and bb.get("stage") == "new" and not bb.get("owner") \
        and 0 <= float(bb.get("propensity") or -1) <= 1 and "harbourlight-foods" in by_id \
        and "harbourlight-foods-sg" not in by_id and "siam-spice-co" not in by_id
    r.record("ingest: dedupe, invalid reg_id blank, new page defaults", ok)

    log = mc.read_text(r.root / "wiki" / "log.md")
    ok = "unmapped | grace | " + EXPORT + ' | industry "Mining"' in log \
        and 'product "Legacy PBX"' in log and f"ingest | grace | {EXPORT} | 47 new" in log
    r.record("ingest: unmapped + ingest lines logged", ok)

    ok = raw.read_bytes() == raw_before and mc.read_text(r.root / "log" / "signals.csv") == signals_before
    r.record("ingest: raw/ and log/signals.csv untouched", ok)

    code, out, err = r.py("ingest.py", "crm", EXPORT, email=GRACE)
    code2, out2, err2 = r.py("ingest.py", "crm", EXPORT, "--force", "--json", email=GRACE)
    d = _json(out2)
    ok = code == 0 and "already ingested" in out and code2 == 0 and not d.get("new") \
        and not d.get("updated")
    r.record("ingest: re-run skipped; --force changes nothing", ok, f"exit {code}/{code2}",
             out + err + out2 + err2)

    code, out, err = r.py("lint.py")
    r.record("lint: clean after ingest (gate)", code == 0, f"exit {code}", out + err)


def t_fetch(r: Runner) -> None:
    fixture = r.root.parent / "acra-fixture.json"
    row = {"_dataset": "d_fixture", "entity_type_description": "Local Company",
           "company_type_description": "Private Company Limited by Shares", "street_name": "1 SECRET ROAD"}
    rows = [
        {**row, "entity_name": "KOPI CORNER PTE. LTD.", "uen": "202640001A",
         "registration_incorporation_date": "2026-10-20", "primary_ssic_code": "56111"},
        {**row, "entity_name": "LANTERN TUITION PTE. LTD.", "uen": "202640002B",
         "registration_incorporation_date": "2026-10-18", "primary_ssic_code": "85492"},
        {**row, "entity_name": "SPRUCE RETAIL PTE. LTD.", "uen": "202640003C",
         "registration_incorporation_date": "2026-10-10", "primary_ssic_code": "47711"},
        {**row, "entity_name": "BYTEFORGE PTE. LTD.", "uen": "202640004D",            # SSIC not in ICP
         "registration_incorporation_date": "2026-10-21", "primary_ssic_code": "62011"},
        {**row, "entity_name": "KIND HEARTS LTD.", "uen": "202640005E",               # excluded type
         "registration_incorporation_date": "2026-10-21", "primary_ssic_code": "85499",
         "company_type_description": "Public Company Limited by Guarantee"},
        {**row, "entity_name": "OLD BAKERY PTE. LTD.", "uen": "202640006F",           # outside lookback
         "registration_incorporation_date": "2026-08-01", "primary_ssic_code": "56111"},
    ]
    mc.write_text(fixture, json.dumps(rows))
    code, out, err = r.py("fetch_dataset.py", "sg-acra-new-cos", "--from-file", str(fixture), "--max", "2",
                          "--json", email=GRACE)
    d = _json(out)
    items = d.get("items", [])
    names = [i.get("company_text") for i in items]
    ok = code == 0 and names == ["KOPI CORNER PTE. LTD.", "LANTERN TUITION PTE. LTD."] and d.get("capped") \
        and items[0].get("reg_id") == "202640001A" and items[0].get("industry") == "fnb" \
        and items[0].get("signal") == "new_company"
    r.record("fetch: dataset rows filtered (ICP SSIC, type, lookback) and capped", ok, f"exit {code}", out + err)
    snaps = [r.root / i.get("snapshot", "-") for i in items]
    texts = [mc.read_text(p) for p in snaps if p.is_file()]
    summaries = [t.split("## Summary", 1)[-1] for t in texts]
    ok = len(texts) == 2 and all(i["snapshot"].startswith(f"raw/signals/{TODAY}/sg-acra-new-cos/") for i in items) \
        and not any("SECRET" in t for t in texts) and all(len(s.split()) <= 60 for s in summaries)
    r.record("fetch: snapshots written, no address, summary <= 60 words", ok, f"{len(texts)} snapshots")

    code, out, err = r.py("fetch_dataset.py", "sg-crm-contract-ends", "--json", email=GRACE)
    items = _json(out).get("items", [])
    ok = code == 0 and items and all(i["market"] == "SG" and i["snapshot"] == EXPORT
                                     and i["signal"] == "contract_ending" for i in items)
    r.record("fetch: internal contract ends cite the CRM export", ok, f"exit {code}, {len(items)} items", out + err)

    src = r.root / "knowledge" / "sources.yaml"
    orig = mc.read_text(src)
    mc.write_text(src, orig + "  - {id: x-no-tos, market: SG, type: news, access: rss, url: http://x.invalid, "
                               "trust: 0.5}\n")
    try:
        code, out, err = r.py("fetch_dataset.py", "x-no-tos", email=GRACE)
        r.record("fetch: source without tos_checked refused -> 1", code == 1 and "tos_checked" in out,
                 f"exit {code}", out + err)
    finally:
        mc.write_text(src, orig)


def t_resolve(r: Runner) -> None:
    snap_dir = r.root / "raw" / "signals" / TODAY / "selftest"
    snap = f"raw/signals/{TODAY}/selftest/item.md"
    mc.write_text(r.root / snap, "# selftest item\n")
    base = {"market": "SG", "source": "selftest", "source_type": "news", "date": TODAY, "snapshot": snap}
    ev = {"name": "Selftest Expo", "year": 2026, "dates": ["2026-12-02"], "venue": "Hall 1", "url": "https://x.example"}
    items = [
        {**base, "url": "u1", "company_text": "Bluefin Bistro", "reg_id": "201215175K", "signal": "new_branch_opened",
         "headline": "Opens a second outlet"},
        {**base, "url": "u2", "company_text": "Copperleaf", "domain": "https://www.copperleafretail.example/about",
         "signal": "funding_round"},
        {**base, "url": "u3", "company_text": "Dovetail Movers Pte. Ltd.", "signal": "contract_win"},
        {**base, "url": "u4", "company_text": "Copperleaf Group", "signal": "funding_round"},
        {**base, "url": "u5", "company_text": "Bluefin Bistro Pte Ltd", "reg_id": "201899999Z",
         "industry": "fnb", "signal": "new_branch_opened"},
        {**base, "url": "u6", "company_text": "Kopi Corner Pte Ltd", "industry": "fnb", "employees": 15,
         "signal": "new_branch_opened"},
        {**base, "url": "u7", "company_text": "Ministry of Kopi", "industry": "fnb", "signal": "contract_win"},
        {**base, "url": "u8", "company_text": "Nimbus Clinics", "signal": "award_party"},
        {**base, "url": "u9", "company_text": "Ghost Co Pte Ltd", "signal": "contract_win",
         "snapshot": f"raw/signals/{TODAY}/selftest/missing.md"},
        {**base, "url": "u10", "market": "MY", "company_text": "Bluefin Bistro", "reg_id": "201215175K",
         "signal": "new_branch_opened"},
        {**base, "url": "u11", "kind": "event", "company_text": "", "event": ev},
        {**base, "url": "u12", "company_text": "Pebble Bay Couriers", "signal": "exhibiting_at_event", "event": ev},
    ]
    items_path = r.root.parent / "items.json"
    mc.write_text(items_path, json.dumps(items))
    sig_path = r.root / "log" / "signals.csv"
    bluefin = r.root / "wiki" / "accounts" / "bluefin-bistro.md"
    before_sig, before_bf = mc.read_text(sig_path), mc.read_page(bluefin, r.root)

    code, out, err = r.py("resolve.py", str(items_path), "--run", "t1", "--attach", email=MEI)
    r.record("resolve: rep is refused -> 1", code == 1, f"exit {code}", out + err)

    code, out, err = r.py("resolve.py", str(items_path), "--run", "t1", "--dry-run", "--json", email=MEI)
    d = _json(out)
    st = {x["url"]: (x["status"], x["account"]) for x in d.get("results", [])}
    s = lambda url: st.get(url, ("?", ""))  # noqa: E731
    ok = code == 0 and mc.read_text(sig_path) == before_sig \
        and s("u1") == ("linked", "bluefin-bistro") and s("u2") == ("linked", "copperleaf-retail") \
        and s("u3") == ("linked", "dovetail-movers") and s("u4")[0] == "review" \
        and s("u5")[0] != "linked" and s("u6")[0] == "new_lead" and s("u7")[0] == "dropped" \
        and s("u8")[0] == "dropped" and s("u9")[0] == "rejected"
    r.record("resolve: id / domain / name link, group -> review, conflict, ICP, rejects", ok, f"exit {code}",
             out + err)
    r.record("resolve: never links across markets", s("u10")[0] != "linked" and s("u10")[1] != "bluefin-bistro",
             str(s("u10")))

    code, out, err = r.py("resolve.py", str(items_path), "--run", "t1", "--attach", "--json", email=GRACE)
    d = _json(out)
    rows = mc.read_csv(sig_path)
    new_rows = [x for x in rows if x.get("run") == "t1"]
    review = [x for x in mc.read_csv(r.root / "log" / "review.csv") if x.get("company_text") == "Copperleaf Group"]
    ok = code == 0 and len(new_rows) == 11 and len(review) == 1 \
        and all(x["status"] in ("linked", "review", "new_lead", "dropped", "rejected") for x in new_rows)
    r.record("resolve: every outcome in log/signals.csv, review row written", ok,
             f"exit {code}, {len(new_rows)} rows, {len(review)} review", out + err)

    bf = mc.read_page(bluefin, r.root)
    ok = "new_branch_opened" in bf.meta.get("signals", []) and f"[source]({snap})" in mc.section(bf.body, "Signals") \
        and all(bf.meta.get(k) == before_bf.meta.get(k) for k in ("owner", "stage", "next_action", "tier"))
    r.record("resolve: --attach adds cited bullet + signals:, nothing else", ok)

    lead = r.root / "wiki" / "accounts" / "kopi-corner.md"
    lp = mc.read_page(lead, r.root) if lead.is_file() else None
    ok = lp is not None and lp.meta.get("stage") == "new" and not lp.meta.get("owner") \
        and lp.meta.get("source") == "selftest" and lp.meta.get("signals") == ["new_branch_opened"]
    r.record("resolve: new lead page (stage new, no owner, cited)", ok)

    evp = r.root / "wiki" / "events" / "selftest-expo-2026.md"
    ep = mc.read_page(evp, r.root) if evp.is_file() else None
    ok = ep is not None and ep.meta.get("matched_accounts") == ["pebble-bay-couriers"] \
        and "[[accounts/pebble-bay-couriers]]" in ep.body
    r.record("resolve: event page with matched exhibitor", ok)

    log = mc.read_text(r.root / "wiki" / "log.md")
    r.record("resolve: resolve + unmapped lines logged",
             "resolve | grace | run t1 |" in log and "unmapped | grace |" in log and "award_party" in log)

    code, out, err = r.py("resolve.py", str(items_path), "--run", "t2", "--attach", "--json", email=GRACE)
    d = _json(out)
    ok = code == 0 and not [x for x in mc.read_csv(sig_path) if x.get("run") == "t2"] \
        and d.get("attached", {}).get("signals_attached") == 0
    r.record("resolve: re-run is idempotent (items seen)", ok, f"exit {code}", out + err)

    labelled = r.root.parent / "labelled.csv"
    mc.write_text(labelled, "id,market,source,company_text,expected_account,reg_id,domain,city,note\n"
                            "1,SG,t,Bluefin Bistro,bluefin-bistro,201215175K,,,\n"
                            "2,SG,t,Dovetail Movers Pte. Ltd.,dovetail-movers,,,,\n"
                            "3,SG,t,Copperleaf Group,copperleaf-retail,,,,\n"
                            "4,SG,t,Northwind Coffee,new,,,,\n"
                            "5,SG,t,Pebble Bay Couriers,reject,,,,\n"
                            "6,SG,t,Umbra Legal LLP,reject,,,,\n")
    code, out, err = r.py("resolve.py", "--eval", str(labelled), "--json")
    sg = _json(out).get("SG", {})
    ok = code == 0 and sg.get("auto_linked") == 3 and sg.get("correct_links") == 2 \
        and sg.get("precision") == 0.667 and sg.get("review") == 2 and len(sg.get("wrong", [])) == 1
    r.record("resolve: --eval precision (auto-links only; LLP != Pte Ltd)", ok, f"exit {code}", out + err)

    code, out, err = r.py("lint.py")
    r.record("lint: clean after resolve --attach", code == 0, f"exit {code}", out + err)


def t_score(r: Runner) -> None:
    hl = r.root / "wiki" / "accounts" / "harbourlight-foods.md"
    before = mc.read_page(hl, r.root)
    runs = [r.py("score.py", "--dry-run", "--json", email=GRACE) for _ in range(2)]
    a, b = _json(runs[0][1]), _json(runs[1][1])
    ok = runs[0][0] == 0 and a.get("results") and a.get("results") == b.get("results") \
        and mc.read_text(hl) == before.text \
        and all(set(x["score_parts"]) == {"fit", "intent", "propensity", "engagement"} for x in a["results"])
    r.record("score: dry run is deterministic and writes nothing", ok, f"exit {runs[0][0]}", runs[0][1] + runs[0][2])

    others = [p.id for p in mc.iter_pages("account", r.root) if mc.norm(p.meta.get("owner")) not in ("", "mei")]
    code, out, err = r.py("score.py", "--id", others[0], email=MEI) if others else (0, "", "")
    r.record("score: rep can't score another rep's account -> 1", bool(others) and code == 1, f"exit {code}", out + err)

    code, out, err = r.py("score.py", "--json", email=GRACE)
    after = mc.read_page(hl, r.root)
    m = after.meta
    ok = code == 0 and m.get("tier") in mc.TIERS and isinstance(m.get("score"), float) \
        and str(m.get("score_updated")) == TODAY and after.body == before.body \
        and all(m.get(k) == before.meta.get(k) for k in ("owner", "stage", "updated", "next_action"))
    r.record("score: writes score fields only", ok, f"exit {code}", out + err)
    log = mc.read_text(r.root / "wiki" / "log.md")
    r.record("score: tier mix logged", "score | grace |" in log)

    mc.update_frontmatter(hl, {"score": 0.05, "risk": []})
    code, out, err = r.py("score.py", "--id", "harbourlight-foods", email=MEI)
    m = mc.read_page(hl, r.root).meta
    r.record("score: owner rescoring + hot flag on a jump", code == 0 and "hot" in mc.as_list(m.get("risk")),
             f"exit {code}, risk {m.get('risk')}", out + err)
    mc.update_frontmatter(hl, {"risk": before.meta.get("risk") or []})


def t_recommend(r: Runner) -> None:
    snap = f"raw/research/rec-test/{TODAY}-site.md"
    mc.write_text(r.root / snap, "# rec-test fixture\n")
    meta = {"type": "account", "id": "rec-test", "name": "Rec Test Pte Ltd", "market": "SG", "stage": "new",
            "industry": "retail", "employees": 50, "products_owned": ["managed-wifi"], "recommended": []}
    path = r.root / "wiki" / "accounts" / "rec-test.md"

    def run(signals: list[str], **over) -> dict:
        body = "# Rec Test\n## Snapshot\n## Signals\n" + "".join(
            f"- {s} — [source]({snap})\n" for s in signals) + "## Pains & hypotheses\n"
        mc.write_page(path, {**meta, **over}, body)
        code, out, _ = r.py("recommend.py", "rec-test", "--json", email=GRACE)
        return _json(out) if code == 0 else {}

    def top(d: dict) -> list[str]:
        return [c["product"] for c in d.get("candidates", [])]

    try:
        d = run(["new_branch_opened — second outlet (2026-10-30)", "contract_win — tender (2026-10-29)",
                 "office_move — old move (2026-03-01)"])
        excl = {e["product"]: e["reason"] for e in d.get("excluded", [])}
        ok = top(d) == ["cloud-phone", "it-care"] and excl.get("managed-wifi") == "already owned" \
            and any("office_move" in s for s in d.get("skipped_signals", [])) \
            and all(ch["source"] == snap for c in d["candidates"] for ch in c["chain"])
        r.record("recommend: rank by pains, skip owned, ignore stale signals", ok, str(top(d)))
        d = run(["funding_round — seed round (2026-10-30)"], products_owned=[])
        r.record("recommend: ties -> typical value, then id", top(d) == ["cloud-phone", "it-care"], str(top(d)))
        d = run(["new_branch_opened — second outlet (2026-10-30)"], employees=320)
        r.record("recommend: outside fits.employees -> no fit", top(d) == [] and "320 staff" in d.get("reason", ""),
                 d.get("reason", ""))
        onto = r.root / "knowledge" / "ontology.yaml"  # the demo ontology has no negative term
        onto_orig = mc.read_text(onto)
        mc.write_text(onto, onto_orig.replace("signals:\n", "signals:\n  layoffs_or_closure: "
                                                          "{negative: true, weight: -0.6, decay_days: 180}\n", 1))
        try:
            d = run(["new_branch_opened — outlet (2026-10-30)", "layoffs_or_closure — closing (2026-10-31)"])
        finally:
            mc.write_text(onto, onto_orig)
        r.record("recommend: active negative signal -> no fit", top(d) == [] and "negative" in d.get("reason", ""),
                 d.get("reason", ""))
        d = run(["new_branch_opened — outlet (2026-10-30)"])
        mc.write_text(path, mc.read_text(path).replace(f"[source]({snap})", "[source](raw/research/rec-test/nope.md)"))
        code, out, _ = r.py("recommend.py", "rec-test", "--json", email=GRACE)
        r.record("recommend: uncited signal is ignored", code == 0 and top(_json(out)) == [], out[-200:])
    finally:
        if path.exists():
            path.unlink()


def t_eval(r: Runner) -> None:
    code, out, err = r.py("eval.py", "--json")
    d = _json(out)
    status = {c["key"]: c["status"] for c in d.get("checks", [])}
    ok = code == 0 and d.get("failed") == 0 and status.get("cited") == "PASS" \
        and status.get("suppression") == "PASS" and status.get("golden") == "PASS" \
        and status.get("resolution") in ("PASS", "PENDING") and status.get("recommendation") == "PENDING"
    r.record("eval: demo passes, later phases pending", ok, f"exit {code}", out + err)
    r.record("eval: A2UI surfaces in skills and fixtures pass", status.get("surfaces") == "PASS", str(status.get("surfaces")))
    bad = r.root / "console" / "test" / "fixtures" / "a2ui" / "zz-planted.json"
    mc.write_text(bad, json.dumps({"surfaceId": "planted", "dataRef": "log/weekly/x.json", "components": [
        {"id": "root", "component": "Column", "children": ["k", "m"]},
        {"id": "k", "component": "KpiTile", "label": "Sent", "value": 212},
        {"id": "m", "component": "Marquee", "text": "hi"},
        {"id": "go", "component": "ActionBar", "actions": [{"label": "Send all", "prompt": "/mama-send"}]}]}))
    try:
        code, out, err = r.py("eval.py", "--json")
        sc = next((c for c in _json(out).get("checks", []) if c["key"] == "surfaces"), {})
        det = " ".join(sc.get("details") or [])
        r.record("eval: typed-in number, unknown component, send action -> surfaces FAIL",
                 code == 1 and sc.get("status") == "FAIL" and "typed in" in det and "Marquee" in det and "send" in det,
                 det[:300], out + err)
    finally:
        bad.unlink(missing_ok=True)

    acc = r.root / "wiki" / "accounts" / "copperleaf-retail.md"
    touches = r.root / "log" / "touches.csv"
    acc_orig, touches_orig = mc.read_text(acc), mc.read_text(touches)
    mc.write_text(acc, acc_orig.replace(
        "## Pains & hypotheses", "- new_branch_opened — heard it somewhere\n## Pains & hypotheses", 1))
    with open(touches, "a", encoding="utf-8", newline="") as fh:
        fh.write("2026-11-03 10:30,mei,harbourlight-foods,optout@quietharbour.example,email,fu2,,,"
                 "drafted,,\n")
    try:
        code, out, err = r.py("eval.py", "--json")
        d = _json(out)
        status = {c["key"]: c["status"] for c in d.get("checks", [])}
        ok = code == 1 and status.get("cited") == "FAIL" and status.get("suppression") == "FAIL"
        r.record("eval: unsourced signal + suppressed draft -> 1", ok, f"exit {code}", out + err)
    finally:
        mc.write_text(acc, acc_orig)
        mc.write_text(touches, touches_orig)

    # Golden recommendation: plant one golden account, then break the page's `recommended`.
    sys.path.insert(0, str(r.root / "scripts"))
    import recommend as rc
    hl = r.root / "wiki" / "accounts" / "harbourlight-foods.md"
    hl_orig = mc.read_text(hl)
    golden = r.root / "evals" / "golden_accounts" / "harbourlight-foods.md"
    prev_today = os.environ.get("MAMA_TODAY")
    os.environ["MAMA_TODAY"] = TODAY
    try:
        best = rc.recommend(r.root, "harbourlight-foods")["candidates"][0]["product"]
    finally:
        if prev_today is None:
            os.environ.pop("MAMA_TODAY", None)
        else:
            os.environ["MAMA_TODAY"] = prev_today
    mc.write_text(golden, "---\ntype: account\nid: harbourlight-foods\nmarket: SG\n---\n# golden\n"
                          f"## Expected\n### Recommendation\n- {best} — test\n### Must not\n- text: \"Ghost Person\"\n")
    try:
        mc.update_frontmatter(hl, {"recommended": [best]})
        code, out, err = r.py("eval.py", "--json")
        st = {c["key"]: c for c in _json(out).get("checks", [])}
        ok = st.get("recommendation", {}).get("status") == "PASS" and st.get("entities", {}).get("status") == "PASS"
        r.record("eval: golden recommendation + entities pass", ok, str({k: st.get(k, {}).get("value")
                                                                         for k in ("recommendation", "entities")}),
                 out + err)
        mc.update_frontmatter(hl, {"recommended": ["managed-wifi" if best != "managed-wifi" else "it-care"]})
        mc.write_text(hl, mc.read_text(hl).replace("## Call brief", "## Call brief\nGhost Person said hi.", 1))
        code, out, err = r.py("eval.py", "--json")
        st = {c["key"]: c["status"] for c in _json(out).get("checks", [])}
        r.record("eval: wrong recommendation + must-not name -> 1",
                 code == 1 and st.get("recommendation") == "FAIL" and st.get("entities") == "FAIL", str(st), out + err)
    finally:
        mc.write_text(hl, hl_orig)
        golden.unlink()


PATTERN_OK = """---
type: pattern
id: first-test
step: first
personas: [owner_md]
pains: [branch_expansion]
signals: [new_branch_opened]
markets: [SG]
lang: en
status: approved
updated: 2026-11-03
---
# first-test
## Structure
## Example (fictional company)
## Rules
"""
DRAFT_OK = ("Hi Rachel,\n\nI saw Harbourlight Foods has a second kitchen opening in Tampines. IT Care covers "
            "helpdesk, device setup and backups for both kitchens.\n\nWorth a 15-minute call?\n\nMei Chen\n"
            "Account Executive, Example Co (fictional)\n\nReply \"unsubscribe\" and I won't email you again.\n")


def t_draft_check(r: Runner) -> None:
    hl = r.root / "wiki" / "accounts" / "harbourlight-foods.md"
    sup = r.root / "wiki" / "suppression.csv"
    hl_orig, sup_orig = mc.read_text(hl), mc.read_text(sup)
    mc.write_text(r.root / "wiki" / "responses" / "patterns" / "first-test.md", PATTERN_OK)
    draft = r.root / "draft.txt"
    mc.write_text(draft, DRAFT_OK)
    base = ["--account", "harbourlight-foods", "--contact", "rachel-goh-harbourlight-foods", "--step", "first",
            "--pattern", "first-test", "--products", "it-care", "--subject", "Your Tampines kitchen",
            "--file", str(draft)]

    def failed(code_out) -> list[str]:
        d = _json(code_out[1])
        return [c["check"] for c in d.get("checks", []) if not c["ok"]]

    try:
        mc.update_frontmatter(hl, {"stage": "researched", "recommended": ["it-care"]})
        res = r.py("draft_check.py", *base, "--save", email=MEI)
        d = _json(res[1])
        r.record("draft_check: clean first email passes + saved", res[0] == 0 and d.get("ok")
                 and str(d.get("saved", "")).startswith("log/drafts/"), str(failed(res)), res[1] + res[2])
        res = r.py("draft_check.py", *base, email=ARUN)
        r.record("draft_check: not the owner -> owner fails", res[0] == 1 and "owner" in failed(res), str(failed(res)))
        mc.write_text(draft, DRAFT_OK.replace("in Tampines", "in Jurong with Acme Bank"))
        res = r.py("draft_check.py", *base, email=MEI)
        r.record("draft_check: fabricated name -> entities fails", res[0] == 1 and failed(res) == ["entities"],
                 str(failed(res)))
        mc.write_text(draft, DRAFT_OK)
        with open(sup, "a", encoding="utf-8", newline="") as fh:
            fh.write("harbourlightfoods.example,domain,unsubscribe,grace,2026-11-01\n")
        res = r.py("draft_check.py", *base, email=MEI)
        r.record("draft_check: suppressed domain -> suppression fails", res[0] == 1 and "suppression" in failed(res),
                 str(failed(res)))
        mc.write_text(sup, sup_orig)
        mc.update_frontmatter(hl, {"signals": ["contract_ending", "new_branch_opened"], "contract_end": "2027-06-01"})
        res = r.py("draft_check.py", *base, email=MEI)
        r.record("draft_check: contract_ending too early -> contract_timing fails",
                 res[0] == 1 and failed(res) == ["contract_timing"], str(failed(res)))
        code, out, _ = r.py("draft_check.py", "--next-window", "--market", "SG", email=MEI)
        r.record("draft_check: next send window is a SG weekday slot",
                 code == 0 and _json(out).get("date") == TODAY and "SGT" in _json(out).get("label", ""), out)
        mc.write_text(hl, hl_orig)
        code, out, err = r.py("eval.py", "--json")
        st = {c["key"]: c["status"] for c in _json(out).get("checks", [])}
        ok = all(st.get(k) == "PASS" for k in ("send_window", "language", "draft_catalog", "fabrication"))
        r.record("eval: saved draft passes the Phase 4 draft checks", ok, str(st), out + err)
        saved = next((r.root / "log" / "drafts").glob("*.md"))
        mc.write_text(saved, mc.read_text(saved).replace("in Tampines", "in Jurong"))
        code, out, err = r.py("eval.py", "--json")
        st = {c["key"]: c["status"] for c in _json(out).get("checks", [])}
        r.record("eval: fabricated name in a saved draft -> 1", code == 1 and st.get("fabrication") == "FAIL", str(st))
    finally:
        mc.write_text(hl, hl_orig)
        mc.write_text(sup, sup_orig)
        for f in (r.root / "log" / "drafts").glob("*.md"):
            f.unlink()
        draft.unlink()


WA_SRC = "raw/research/harbourlight-foods/2026-10-20-site.md"


def t_send(r: Runner) -> None:
    """send.py approve-then-send on the fake transport (ADR-0007)."""
    root = r.root
    hl = root / "wiki" / "accounts" / "harbourlight-foods.md"
    con = root / "wiki" / "contacts" / "rachel-goh-harbourlight-foods.md"
    keep = [hl, con, root / "wiki" / "suppression.csv", root / "log" / "touches.csv", root / "reps" / "mei.md",
            root / "knowledge" / "sending.yaml", root / "wiki" / "log.md"]
    orig = {p: mc.read_text(p) for p in keep if p.is_file()}
    cfg_dir = root.parent / "mama-config"
    mc.write_text(root / "wiki" / "responses" / "patterns" / "first-test.md", PATTERN_OK)
    draft = root / "draft.txt"

    def sp(script: str, *args: str, email: str = MEI, now: str = "2026-11-03 10:00", **extra) -> tuple[int, str]:
        env = r.env(email, MAMA_SEND_TRANSPORT="fake", MAMA_NOW=now, MAMA_CONFIG_DIR=str(cfg_dir), **extra)
        proc = subprocess.run([sys.executable, str(root / "scripts" / script), *args], cwd=str(root),
                              capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=300)
        return proc.returncode, proc.stdout + proc.stderr

    def preview(**kw) -> dict:
        return _json(sp("send.py", "--preview", "--json", **kw)[1])

    def send(pid: str, items: str = "all", **kw) -> tuple[int, dict]:
        code, out = sp("send.py", "--send", pid, "--items", items, "--json", **kw)
        return code, _json(out)

    def problems(p: dict) -> str:
        return " ".join(" ".join(i.get("problems", [])) for i in p.get("items", []))

    def save_email() -> None:
        mc.write_text(draft, DRAFT_OK)
        code, out = sp("draft_check.py", "--account", "harbourlight-foods", "--contact",
                       "rachel-goh-harbourlight-foods", "--step", "first", "--pattern", "first-test", "--products",
                       "it-care", "--subject", "Your Tampines kitchen", "--file", str(draft), "--save")
        if code != 0:
            raise RuntimeError(f"draft_check failed: {out[:500]}")

    def clean_touches() -> None:  # Harbourlight starts with no touches, so `first` is unsent
        lines = orig[root / "log" / "touches.csv"].splitlines(keepends=True)
        mc.write_text(root / "log" / "touches.csv", "".join(ln for ln in lines if "harbourlight-foods" not in ln))

    def reset() -> None:
        for p_, t in orig.items():
            mc.write_text(p_, t)
        clean_touches()
        mc.update_frontmatter(hl, {"stage": "researched", "recommended": ["it-care"]})
        for folder in ("drafts", "outbox"):
            for f in (root / "log" / folder).glob("*"):
                if f.name != ".gitkeep":
                    f.unlink()
        (root / "log" / "approvals.csv").unlink(missing_ok=True)

    def enable(on: bool = True) -> None:
        mc.write_text(root / "knowledge" / "sending.yaml", f"enabled: {'true' if on else 'false'}\n"
                      "channels: {email: true, whatsapp: true}\nmax_per_run: 25\n")

    try:
        reset()
        save_email()
        enable(False)
        p = preview()
        ready = bool(p.get("items")) and p["items"][0].get("ok")
        code, d = send(p.get("id", "x"))
        r.record("send: preview shows a READY item; send refused while sending is off",
                 ready and code == 1 and "switched off" in d.get("error", ""), str(d) + problems(p))
        enable()
        code, d = send(p["id"], MAMA_RUNNER="1")
        r.record("send: the nightly runner is refused", code == 1 and "runner" in d.get("error", ""), str(d))
        code, d = send(p["id"], email=ARUN)
        r.record("send: another rep cannot use mei's preview", code == 1 and "belongs to mei" in d.get("error", ""),
                 str(d))
        r.record("send: outside the window -> window_now blocks",
                 "window_now" in problems(preview(now="2026-11-03 12:00")), problems(preview(now="2026-11-03 12:00")))
        r.record("send: public holiday -> window_now blocks",
                 "holiday" in problems(preview(now="2026-11-09 10:00")), problems(preview(now="2026-11-09 10:00")))
        with open(root / "wiki" / "suppression.csv", "a", encoding="utf-8", newline="") as fh:
            fh.write("harbourlightfoods.example,domain,unsubscribe,grace,2026-11-01\n")
        r.record("send: suppressed domain -> suppression blocks", "suppression" in problems(preview()))
        mc.write_text(root / "wiki" / "suppression.csv", orig[root / "wiki" / "suppression.csv"])
        mc.update_frontmatter(root / "reps" / "mei.md", {"daily_quota": 0})
        p = preview()
        code, d = send(p["id"])
        r.record("send: over the daily quota -> refused", code == 1 and "quota" in d.get("error", ""), str(d))
        mc.write_text(root / "reps" / "mei.md", orig[root / "reps" / "mei.md"])
        p = preview()
        saved = next((root / "log" / "drafts").glob("*.md"))
        before = mc.read_text(saved)
        mc.write_text(saved, before.replace("Worth a 15-minute call?", "Worth a quick call?"))
        code, d = send(p["id"])
        r.record("send: draft changed after the preview -> refused",
                 code == 1 and "changed since the preview" in json.dumps(d), str(d))
        mc.write_text(saved, before)

        p = preview()
        code, d = send(p["id"], "1")
        res = (d.get("results") or [{}])[0]
        appr = mc.read_csv(root / "log" / "approvals.csv")
        sent = [t for t in mc.load_touches(root) if t.get("status") == "sent" and t.get("ref", "").startswith("gmail:")]
        acc = mc.read_page(hl, root)
        ok = code == 0 and res.get("status") == "sent" and str(res.get("ref", "")).startswith("gmail:") \
            and [a["decision"] for a in appr].count("sent") == 1 and "refused" in [a["decision"] for a in appr] \
            and len(sent) == 1 and sent[0]["ref"] == res["ref"] \
            and acc.meta.get("stage") == "contacted" and res["ref"] in acc.body \
            and mc.read_page(saved, root).meta.get("sent_ref") == res["ref"]
        r.record("send: approved email -> one approval, one sent touch, stage contacted", ok,
                 f"{d} decisions={[a['decision'] for a in appr]} sent={len(sent)} "
                 f"stage={acc.meta.get('stage')} in_body={res.get('ref', '?') in acc.body}")
        code, d = send(p["id"], "1")
        r.record("send: same item twice -> refused (already sent)", code == 1 and "already sent" in json.dumps(d), str(d))
        code, out, err = r.py("eval.py", "--json")
        st = {c["key"]: c["status"] for c in _json(out).get("checks", [])}
        r.record("eval: approved send passes the send checks",
                 all(st.get(k) == "PASS" for k in ("send_approval", "send_window_sent", "send_suppressed")), str(st))
        with open(root / "log" / "touches.csv", "a", encoding="utf-8", newline="") as fh:
            fh.write("2026-11-03 10:05,mei,harbourlight-foods,rachel-goh-harbourlight-foods,email,fu1,first-test,,"
                     "sent,,gmail:not-approved\n")
        code, out, err = r.py("eval.py", "--json")
        st = {c["key"]: c["status"] for c in _json(out).get("checks", [])}
        r.record("eval: a script send without an approval -> send_approval FAIL", code == 1
                 and st.get("send_approval") == "FAIL", str(st))

        # WhatsApp
        reset()
        enable()
        wa = ["--account", "harbourlight-foods", "--contact", "rachel-goh-harbourlight-foods", "--step", "first",
              "--channel", "whatsapp", "--pattern", "first-test", "--products", "it-care"]
        tpl = ["--wa-template", "first-new-branch-wa", "--wa-params", "Rachel|Tampines kitchen"]
        mc.update_frontmatter(con, {"whatsapp": "+6591234567", "whatsapp_opt_in": True})
        code, out = sp("draft_check.py", *wa, *tpl)
        fails = [c["check"] for c in _json(out).get("checks", []) if not c["ok"]]
        r.record("draft_check: WhatsApp without consent date and source -> consent fails",
                 code == 1 and fails == ["consent"], str(fails))
        mc.update_frontmatter(con, {"whatsapp_opt_in_date": "2026-10-30", "whatsapp_opt_in_source": WA_SRC})
        mc.write_text(draft, "Hi Rachel, quick question about your Tampines kitchen. Reply STOP to opt out.\n")
        with open(root / "log" / "touches.csv", "a", encoding="utf-8", newline="") as fh:
            fh.write("2026-11-01 09:00,mei,harbourlight-foods,rachel-goh-harbourlight-foods,whatsapp,reply,,,"
                     "replied,interested,raw/replies/x.md\n")
        code, out = sp("draft_check.py", *wa, "--file", str(draft))
        fails = [c["check"] for c in _json(out).get("checks", []) if not c["ok"]]
        r.record("draft_check: WhatsApp free text after the 24 h window -> template fails",
                 code == 1 and "template" in fails, str(fails))
        clean_touches()
        code, out = sp("draft_check.py", *wa, "--wa-template", "first-office-move-wa", "--wa-params",
                       "Rachel|Harbourlight Foods")
        fails = [c["check"] for c in _json(out).get("checks", []) if not c["ok"]]
        r.record("draft_check: WhatsApp template stating a signal the account lacks -> template fails",
                 code == 1 and fails == ["template"], str(fails))
        code, out = sp("draft_check.py", *wa, *tpl, "--save")
        d = _json(out)
        r.record("draft_check: WhatsApp template with consent passes + saved",
                 code == 0 and "new Tampines kitchen" in d.get("body", "") and d.get("saved"), out[:600])
        p = preview()
        code, d = send(p.get("id", "x"))
        res = (d.get("results") or [{}])[0]
        code2, out2, _ = r.py("eval.py", "--json")
        st = {c["key"]: c["status"] for c in _json(out2).get("checks", [])}
        r.record("send: approved WhatsApp template -> wa: ref, consent eval passes",
                 code == 0 and str(res.get("ref", "")).startswith("wa:wamid.") and st.get("send_consent") == "PASS",
                 str(d) + str(st) + problems(p))
    finally:
        reset()
        mc.write_text(root / "log" / "touches.csv", orig[root / "log" / "touches.csv"])
        (root / "wiki" / "responses" / "patterns" / "first-test.md").unlink(missing_ok=True)
        draft.unlink(missing_ok=True)


def t_company_check(r: Runner) -> None:
    """registry_data.py + company_check.py on fictional fixtures (examples/demo/company-check/fixtures)."""
    root = r.root
    fx = root / "company-check" / "fixtures"
    code, out, err = r.py("registry_data.py", "refresh", "--from-dir", str(fx), email=MEI)
    st = _json(r.py("registry_data.py", "stats", "--json", email=MEI)[1])
    c = st.get("counts", {})
    r.record("company_check: index builds from fixtures (live = Live Company + Live)",
             code == 0 and c.get("acra_rows") == 29 and c.get("live") == 28 and c.get("uen_rows") == 30,
             str(c), out + err)
    cc = {x["check"]: x["ok"] for x in st.get("crosscheck", [])}
    r.record("company_check: cross-check flags counts far from 2.12M / 624K", cc == {"uen_register_rows": False,
                                                                                 "live_entities": False}, str(cc))

    def check(q: str, *extra: str) -> dict:
        return _json(r.py("company_check.py", "check", q, "--json", *extra, email=MEI)[1])

    def res(d: dict) -> dict:
        return {x["id"]: x["result"] for x in d.get("checks", [])}

    d = check("202012345K")
    x = res(d)
    r.record("company_check: healthy company, no web yet -> Registry OK", d.get("verdict") == "Registry OK - needs web check"
             and x.get("C1") == "pass" and x.get("P2") == "pass" and x.get("A2") == "pass" and x.get("E1") == "unknown",
             str(d.get("verdict")) + str(x))
    d = check("Brightpath Logistics")
    r.record("company_check: lookup by name", d.get("uen") == "202012345K", str(d.get("how")))
    d = check("201811111A")
    x = res(d)
    r.record("company_check: AR overdue + shared address + shell + name changes -> Caution",
             d.get("verdict") == "Caution" and x.get("C1") == "fail" and x.get("P2") == "warn"
             and x.get("R2") == "warn" and x.get("R3") == "warn", str(x))
    x = res(check("202599999B"))
    r.record("company_check: new company -> first AR n/a, age warn", x.get("C1") == "n/a" and x.get("C3") == "warn", str(x))
    d = check("201500001C")
    r.record("company_check: struck off -> Not active", d.get("verdict") == "Not active", str(d.get("verdict")))
    d = check("53212345K")
    r.record("company_check: HDB home-based -> address hidden (rule 8)", res(d).get("P3") == "info"
             and "TAMPINES" not in json.dumps(d) and "home-based" in d.get("address", "").lower(), d.get("address", ""))
    r.record("company_check: BCA contractor", res(check("201900002D")).get("A1") == "pass")
    d = check("Harbour Light Trading")
    r.record("company_check: two same-name entities -> Ambiguous with candidates",
             d.get("verdict") == "Ambiguous" and len(d.get("candidates", [])) == 2, str(d.get("candidates")))
    ev = root.parent / "ev-good.json"
    mc.write_text(ev, json.dumps({"website": {"url": "https://brightpath.example", "shows_uen": True,
                                              "snapshot": "company-check/evidence/202012345K/x.md"},
                                  "premises": {"seen": True, "detail": "office on contact page"},
                                  "employees": {"min": 12, "detail": "team of 12 on the website"},
                                  "activity": [{"date": "2026-09-01", "what": "new contract"}], "adverse": []}))
    d = check("202012345K", "--evidence", str(ev), "--save")
    rep_md = root / "company-check" / "reports" / "2026-11-03-202012345K.md"
    r.record("company_check: evidence -> Verified, report + log saved", d.get("verdict") == "Verified"
             and rep_md.is_file() and "Open Data Licence" in mc.read_text(rep_md)
             and "check | mei | company-check/202012345K" in mc.read_text(root / "wiki" / "log.md"), str(d.get("verdict")))
    rep_text = mc.read_text(rep_md) if rep_md.is_file() else ""
    r.record("company_check: .md is a short audit record (no emoji, data in .json)",
             rep_md.with_suffix(".json").is_file() and "Verified" in rep_text and "C1" in rep_text
             and not any(ch in rep_text for ch in "✅❌⚠❔ℹ"), "", rep_text[:400])
    code, out, _ = r.py("company_check.py", "check", "202012345K", email=MEI)
    r.record("company_check: JSON by default", _json(out).get("uen") == "202012345K", out[:200])
    bad = root.parent / "ev-bad.json"
    mc.write_text(bad, json.dumps({"adverse": [{"what": "police warning about a scam (news)", "date": "2026-10-01",
                                                 "about": "company"}]}))
    r.record("company_check: recent adverse media about the company -> Red flag",
             check("202012345K", "--evidence", str(ev), "--evidence", str(bad)).get("verdict") == "Red flag")
    mc.write_text(bad, json.dumps({"adverse": [{"what": "old fine on a subsidiary", "date": "2012-01",
                                                 "about": "subsidiary"}]}))
    r.record("company_check: historic or subsidiary adverse item -> R1 warn, not a red flag",
             res(check("202012345K", "--evidence", str(ev), "--evidence", str(bad))).get("R1") == "warn")
    few = root.parent / "ev-few.json"
    mc.write_text(few, json.dumps({"employees": {"max": 2, "detail": "owner and one assistant"}}))
    r.record("company_check: evidence of <= 3 people -> E1 fail", res(check("202012345K", "--evidence", str(few))).get("E1") == "fail")
    code, out, err = r.py("company_check.py", "batch", "--file", str(fx / "acra" / "d_demo_acra.csv"), "--json", email=MEI)
    rows = _json(out) if out.strip().startswith("[") else []
    r.record("company_check: batch over a CSV", code == 0 and len(rows) == 29, out[-300:] + err)
    est = root.parent / "ev-est.json"
    mc.write_text(est, json.dumps({"employees": {"max": 2, "estimate": True, "source": "rocketreach"},
                                   "vendor": [{"name": "rocketreach", "employees": "1-2"}]}))
    r.record("company_check: vendor headcount estimate <= 3 -> E1 warn, never fail",
             res(check("202012345K", "--evidence", str(est))).get("E1") == "warn")

    # D1 business email (email_check.py): DNS answered from a fixture, nothing sent, never in the verdict or score
    dnsfx = root.parent / "dns-fixture.json"
    mc.write_text(dnsfx, json.dumps({
        "brightpath.example": {"mx": ["mx1.brightpath.example"], "spf": True, "dmarc": True, "created": "2015-04-01"},
        "gmail.com": {"mx": ["gmail-smtp-in.l.google.com"], "spf": True, "dmarc": True},
        "nomail.example": {"mx": [], "has_a": False},
        "brightpath-sg.example": {"mx": ["mx.brightpath-sg.example"], "created": "2026-10-01"},
        "acme-other.example": {"mx": ["mx.acme-other.example"], "spf": True, "created": "2010-01-01"},
        "nullmx.example": {"mx": [""]},
        "mbx.example": {"mx": ["mx.mbx.example"], "smtp": {"users": ["sales", "john.tan"]}},
        "br1ghtpath.example": {"mx": ["mx.bl.example"], "spf": True},
        "catchall.example": {"mx": ["mx.catchall.example"], "smtp": {"catch_all": True}},
        "refuses.example": {"mx": ["mx.refuses.example"], "smtp": "blocked"},
        "gmai.com": {"mx": ["mail.parked.example"]}}))
    os.environ["MAMA_DNS_FIXTURE"] = str(dnsfx)
    try:
        def d1(*emails: str, evid: str = "") -> dict:
            a = [x for e in emails for x in ("--email", e)] + (["--evidence", evid] if evid else [])
            dd = check("202012345K", *a)
            return {**next((c for c in dd.get("checks", []) if c["id"] == "D1"), {}), "_v": dd.get("verdict"),
                    "_s": dd.get("score")}
        base = check("202012345K", "--evidence", str(ev))
        c = d1("sales@brightpath.example", evid=str(ev))
        r.record("company_check: D1 company domain = website, MX, SPF/DMARC, old domain -> pass; verdict + score unchanged",
                 c.get("result") == "pass" and c.get("_v") == base.get("verdict") and c.get("_s") == base.get("score"),
                 str(c))
        c = d1("brightpath.sg@gmail.com", evid=str(ev))
        r.record("company_check: D1 free webmail receives mail -> pass with a note, verdict unchanged",
                 c.get("result") == "pass" and "free webmail" in c.get("detail", "") and c.get("_v") == "Verified", str(c))
        r.record("company_check: D1 throwaway-inbox domain -> fail",
                 d1("x@mailinator.com").get("result") == "fail")
        r.record("company_check: D1 badly formed address -> fail", d1("sales@@brightpath").get("result") == "fail")
        r.record("company_check: D1 domain with no mail servers -> fail",
                 "no mail servers" in d1("a@nomail.example").get("detail", ""))
        r.record("company_check: D1 domain that does not exist -> fail",
                 "does not exist" in d1("a@ghost.example").get("detail", ""))
        c = d1("info@brightpath-sg.example")
        r.record("company_check: D1 new domain without SPF/DMARC but receives mail -> pass, both noted",
                 c.get("result") == "pass" and "new domain" in c.get("detail", "") and "SPF" in c.get("detail", ""), str(c))
        c = d1("info@acme-other.example", evid=str(ev))
        r.record("company_check: D1 domain matching neither website nor name -> pass, mismatch noted",
                 c.get("result") == "pass" and "does not match" in c.get("detail", ""), str(c))
        r.record("company_check: D1 placeholder or tracking address (example.com, sentry.wixpress.com) -> fail",
                 d1("a@example.com").get("result") == "fail" and d1("x1@sentry.wixpress.com").get("result") == "fail")
        r.record("company_check: D1 result is only ever pass, fail or unknown (no warn)",
                 all(d1(e).get("result") in ("pass", "fail") for e in ("brightpath.sg@gmail.com", "info@acme-other.example",
                                                                         "a@nomail.example", "info@brightpath-sg.example")))
        c = d1("brightpath.sg@gmail.com", "sales@brightpath.example", evid=str(ev))
        r.record("company_check: D1 several addresses -> the best-supported one", c.get("result") == "pass"
                 and "best of 2" in c.get("detail", ""), str(c))
        r.record("company_check: D1 doubled or leading dot in the local part -> fail",
                 d1("dot..dot@gmail.com").get("result") == "fail" and d1(".lead@gmail.com").get("result") == "fail")
        r.record("company_check: D1 null MX (domain refuses all mail) -> fail",
                 "null MX" in d1("a@nullmx.example").get("detail", ""))
        c = d1("someone@gmai.com")
        r.record("company_check: D1 misspelt free-mail domain (gmai.com) -> fail as a typo",
                 c.get("result") == "fail" and "misspelling of gmail.com" in c.get("detail", ""), str(c))
        c = d1("sales@mbx.example")
        r.record("company_check: D1 mail server confirms the mailbox -> pass, 'mailbox confirmed'",
                 c.get("result") == "pass" and "mailbox confirmed" in c.get("detail", ""), str(c))
        c = d1("nobody@mbx.example")
        r.record("company_check: D1 mail server says the mailbox does not exist -> fail",
                 c.get("result") == "fail" and "mailbox does not exist" in c.get("detail", ""), str(c))
        c = d1("anyone@catchall.example")
        r.record("company_check: D1 catch-all server -> pass, noted as not confirmable",
                 c.get("result") == "pass" and "accepts any mailbox" in c.get("detail", ""), str(c))
        c = d1("anyone@refuses.example")
        r.record("company_check: D1 server refuses the check -> not failed on that alone, noted",
                 c.get("result") == "pass" and "refused the check" in c.get("detail", ""), str(c))
        c = d1("info@br1ghtpath.example", evid=str(ev))
        r.record("company_check: D1 lookalike of the company's own website domain -> fail",
                 c.get("result") == "fail" and "lookalike" in c.get("detail", ""), str(c))
        dd = check("202012345K", "--email", "sales@mbx.example")
        c = next((x for x in dd.get("checks", []) if x["id"] == "D1"), {})
        r.record("company_check: D1 carries the mailbox status (confirmed / not found / can't verify / not checked)",
                 c.get("mailbox") == "confirmed", str(c))
        ecsv = root.parent / "emails.csv"
        mc.write_text(ecsv, "uen,name,website,email\n" + "".join(
            f"2020{i:05d}K,Firm {i},,info@mbx.example\n" for i in range(12)) + "2021000001K,Solo,,nobody@mbx.example\n"
            + "2021000002K,Uni,,s\u00e4les@mbx.example\n" + "2021000003K,Emo,,a\U0001F600@mbx.example\n")
        code, out, err = r.py("email_check.py", "batch", "--file", str(ecsv), email=MEI)
        rows = _json(out) if out.strip().startswith("[") else []
        by = {x["uen"]: x for x in rows}
        r.record("company_check: D1 batch: same address on 12 companies -> fail as shared; mailbox not checked by default",
                 len(rows) == 15 and by.get("2020" + "00000K", {}).get("result") == "fail"
                 and by.get("2020" + "00000K", {}).get("shared_by") == 12
                 and by.get("2021000001K", {}).get("mailbox") == "not checked"
                 and by.get("2021000001K", {}).get("result") == "pass", out[-400:] + err)
        r.record("company_check: D1 unicode letters allowed, emoji refused",
                 by.get("2021000002K", {}).get("result") == "pass" and by.get("2021000003K", {}).get("result") == "fail",
                 str(by.get("2021000002K")) + str(by.get("2021000003K")))
        sys.path.insert(0, str(root / "scripts"))
        import email_check as emc  # noqa: E402
        cls = {m: emc._classify(c_, m) for c_, m in [
            (550, "5.1.1 The email account that you tried to reach does not exist"), (550, "No Such User Here"),
            (550, "5.7.1 Service unavailable, Client host blocked using Spamhaus"), (550, "Recipient rejected"),
            (450, "4.2.0 Greylisted, try again"), (550, "5.4.1 Recipient address rejected: Access denied. AS(201806281)"),
            (553, "sorry, relaying denied")]}
        r.record("company_check: D1 server replies: no-such-user -> not found; policy, vague or 4xx -> can't verify",
                 list(cls.values()) == ["no_user", "no_user", "blocked", "blocked", "temp", "no_user", "blocked"], str(cls))
        mc.write_text(ecsv, "uen,name,website,email\n" + "".join(
            f"2022{i:05d}K,Mbx Fund {i},,info@mbx.example\n" for i in range(11)))
        code, out, err = r.py("email_check.py", "batch", "--file", str(ecsv), email=MEI)
        rows = _json(out) if out.strip().startswith("[") else []
        r.record("company_check: D1 group address on 11 entities of the same brand (Mbx Fund -> mbx.example) -> pass",
                 len(rows) == 11 and all(x["result"] == "pass" and "group address" in x["detail"] for x in rows), out[-300:])
        r.record("company_check: D1 real short or own-website domains are not 'misspellings' (man.com, ycloud.com)",
                 emc.typo_of("man.com", ["msn.com"]) == "" and emc.typo_of("ycloud.com", ["icloud.com"], "https://ycloud.com") == ""
                 and emc.typo_of("gamil.com", ["gmail.com"]) == "gmail.com")
        r.record("company_check: D1 own second domains are not lookalikes; digit swaps and near-misses are",
                 emc.lookalike_of("trustifysg.com", "https://trustify.com.sg") == ""
                 and emc.lookalike_of("sensenow.ai", "https://sensenowai.com") == ""
                 and emc.lookalike_of("br1ghtpath.example", "https://brightpath.example") == "brightpath.example"
                 and emc.lookalike_of("gingaporesecurityforce.com", "https://singaporesecurityforce.com") != "")
        r.record("company_check: D1 generic vs possibly personal address noted (rule 8)",
                 "personal" in d1("john.tan@mbx.example").get("detail", "")
                 and "personal" not in d1("sales@mbx.example").get("detail", ""))
        r.record("company_check: D1 unknown when no email is on record",
                 d1(evid=str(ev)).get("result") == "unknown")
    finally:
        os.environ.pop("MAMA_DNS_FIXTURE", None)

    # size focus: web headcount + revenue; ACRA is never an employee signal
    def e1(d: dict) -> dict:
        return next((c for c in d.get("checks", []) if c["id"] == "E1"), {})

    d = check("202012345K")
    r.record("company_check: no ACRA size hints (no E2), E1 unknown text names no ACRA/officers",
             "E2" not in res(d) and not re.search(r"ACRA|officer", e1(d).get("detail", ""), re.I), str(e1(d)))
    hc = root.parent / "ev-hc.json"
    mc.write_text(hc, json.dumps({"headcount": [
        {"kind": "size_band", "min": 1, "max": 10, "detail": "1-10 band", "source": "JobStreet", "estimate": True},
        {"kind": "stated", "min": 12, "detail": "team of 12 on About page", "source": "company site",
         "snapshot": "company-check/evidence/202012345K/hc.md"}]}))
    c = e1(check("202012345K", "--evidence", str(hc)))
    r.record("company_check: stated headcount beats an estimate band -> E1 pass citing the source",
             c.get("result") == "pass" and "company site" in c.get("detail", "") and "estimate" not in c.get("detail", ""),
             str(c))
    mc.write_text(hc, json.dumps({"headcount": [{"kind": "job_postings", "min": 6, "source": "MyCareersFuture",
                                                 "detail": "6 distinct postings since 2026-01"}]}))
    r.record("company_check: 6 MyCareersFuture postings -> E1 pass",
             e1(check("202012345K", "--evidence", str(hc))).get("result") == "pass")
    mc.write_text(hc, json.dumps({"headcount": [{"kind": "size_band", "min": 1, "max": 10, "source": "JobStreet",
                                                 "detail": "1-10 band", "estimate": True}]}))
    c = e1(check("202012345K", "--evidence", str(hc)))
    r.record("company_check: a 1-10 band alone is inconclusive -> E1 unknown (never fail), band shown",
             c.get("result") == "unknown" and "JobStreet" in c.get("detail", ""), str(c))
    mc.write_text(hc, json.dumps({"headcount": [{"kind": "size_band", "min": 11, "max": 50, "source": "JobStreet",
                                                 "detail": "11-50 band", "estimate": True}]}))
    c = e1(check("202012345K", "--evidence", str(hc)))
    r.record("company_check: an 11-50 band -> E1 pass marked estimate",
             c.get("result") == "pass" and "estimate" in c.get("detail", ""), str(c))
    rv = root.parent / "ev-rev.json"
    mc.write_text(rv, json.dumps({"revenue": [{"min": 5000000, "max": 10000000, "currency": "SGD", "year": 2025,
                                               "detail": "S$5-10M turnover band", "source": "SME 1000"}]}))
    base_d = check("202012345K", "--evidence", str(ev))
    rev_d = check("202012345K", "--evidence", str(ev), "--evidence", str(rv))
    s1 = next((c for c in rev_d.get("checks", []) if c["id"] == "S1"), {})
    r.record("company_check: revenue -> S1 info with S$ and source, score and verdict unchanged",
             s1.get("result") == "info" and "S$" in s1.get("detail", "") and "SME 1000" in s1.get("detail", "")
             and rev_d.get("score") == base_d.get("score") and rev_d.get("verdict") == base_d.get("verdict")
             and (rev_d.get("size") or {}).get("revenue"), str(s1) + str(rev_d.get("size")))
    mc.write_text(rv, json.dumps({"revenue": [{"min": 33000000, "max": 33000000, "source": "Infobel",
                                               "estimate": True}]}))
    s1 = next((c for c in check("202012345K", "--evidence", str(rv)).get("checks", []) if c["id"] == "S1"), {})
    r.record("company_check: revenue with no currency -> 'currency unknown', never S$",
             "33M (currency unknown)" in s1.get("detail", "") and "S$" not in s1.get("detail", ""), str(s1))
    sv = root.parent / "ev-sites.json"
    mc.write_text(sv, json.dumps({"sites": [
        {"kind": "outlet", "name": "Brightpath Tampines", "area": "Tampines", "source": "company site"},
        {"kind": "outlet", "name": "Brightpath Jurong", "area": "Jurong East", "source": "company site"},
        {"kind": "outlet", "name": "Brightpath Jurong", "area": "Jurong East", "source": "news"}]}))
    site_d = check("202012345K", "--evidence", str(ev), "--evidence", str(sv), "--save")
    s2 = next((c for c in site_d.get("checks", []) if c["id"] == "S2"), {})
    rep_text = mc.read_text(rep_md) if rep_md.is_file() else ""
    r.record("company_check: 2 distinct outlets (dupe dropped) -> S2 info multi-site, score unchanged, in report",
             s2.get("result") == "info" and s2.get("detail", "").startswith("2 outlets")
             and (site_d.get("size") or {}).get("sites", {}).get("multi") is True
             and site_d.get("score") == base_d.get("score") and "Sites / outlets: 2 outlets" in rep_text,
             str(s2) + rep_text[-300:])
    code, out, err = r.py("company_check.py", "leads", "--save", "--json", email=MEI)
    leads = _json(out[out.index("["):]) if "[" in out else []
    r.record("company_check: ACRA leads = live ICP companies with clean filings, not home-based or shared",
             code == 0 and [x["reg_id"] for x in leads] == ["202012345K"] and leads[0]["industry"] == "logistics",
             out[-400:] + err)
    lead_csv = root / "company-check" / "leads" / "2026-11-03-acra-leads.csv"
    vj = root.parent / "vendor.json"
    mc.write_text(vj, json.dumps({"202012345K": {"employees": "11-50", "domain": "brightpath.example",
                                                 "vendor": "companydata"}}))
    code, out, err = r.py("company_check.py", "enrich-leads", str(lead_csv), str(vj), email=MEI)
    rows = mc.read_csv(lead_csv) if lead_csv.is_file() else []
    r.record("company_check: vendor enrichment fills employees/domain and flags the ICP size band",
             code == 0 and rows and rows[0].get("icp_size") == "yes" and rows[0].get("domain") == "brightpath.example",
             out + err)

    # bulk table: saved web reports are reused, registry-only rows stay blank, queue resumes the web phase
    mc.write_text(hc, json.dumps({"headcount": [{"kind": "size_band", "min": 50, "detail": "above 50 (EMIS profile)",
                                                 "source": "EMIS", "estimate": True}]}))
    c = e1(check("202012345K", "--evidence", str(hc)))
    r.record("company_check: headcount text has no double brackets",
             c.get("result") == "pass" and ") (" not in c.get("detail", "") and "((" not in c.get("detail", ""),
             str(c))
    bulk = root.parent / "bulk.csv"
    mc.write_text(bulk, "uen\n202012345K\n202012345K\n201811111A\n202599999B\n201500001C\n201900002D\n")
    code, out, err = r.py("company_check.py", "batch", "--file", str(bulk), "--json", email=MEI)
    rows = _json(out) if out.strip().startswith("[") else []
    by = {x.get("uen"): x for x in rows}
    web, reg = by.get("202012345K") or {}, by.get("201900002D") or {}
    cols = {"verdict", "score", "evidence_level", "employees", "employees_source", "revenue", "revenue_source",
            "sites_count", "multi_site", "sites_source", "website", "gebiz", "bca", "adverse", "report"}
    r.record("company_check: bulk table has size + source columns; saved web report reused; dupes dropped",
             code == 0 and len(rows) == 5 and cols <= set(web) and web.get("evidence_level") == "web"
             and web.get("employees") and web.get("employees_source") and str(web.get("sites_count")) == "2"
             and web.get("multi_site") == "yes" and reg.get("evidence_level") == "registry"
             and not reg.get("employees") and not reg.get("sites_count"), json.dumps(rows)[:600] + err)
    code, out, err = r.py("company_check.py", "batch", "--file", str(bulk), "--save", email=MEI)
    stem = root / "company-check" / "reports" / "batch-2026-11-03"
    xl = stem.with_suffix(".xlsx")
    try:
        import zipfile
        with zipfile.ZipFile(xl) as z:
            sheet = z.read("xl/worksheets/sheet1.xml").decode()
            xl_ok = z.testzip() is None and "BRIGHTPATH" in sheet and sheet.count("<row ") == 6
    except (OSError, KeyError, zipfile.BadZipFile):
        xl_ok = False
    r.record("company_check: bulk --save writes CSV + Excel + JSON data (no view: ADR-0009)",
             code == 0 and stem.with_suffix(".csv").is_file() and xl_ok
             and len(_json(mc.read_text(stem.with_suffix(".json"))).get("rows", [])) == 5, out[-300:] + err)
    code, out, err = r.py("company_check.py", "batch", "--file", str(bulk), "--queue", email=MEI)
    q = [x.get("uen") for x in (_json(out) if out.strip().startswith("[") else [])]
    r.record("company_check: --queue lists live companies without a web report, Caution first",
             code == 0 and "202012345K" not in q and "201500001C" not in q and q[:1] == ["201811111A"]
             and "201900002D" in q, str(q) + err)
    # never claim an unsearched result: headcount-only evidence leaves adverse/activity unknown
    mc.write_text(hc, json.dumps({"headcount": [{"kind": "stated", "min": 25, "source": "MyCareersFuture"}]}))
    plain = check("201900002D")
    d = check("201900002D", "--evidence", str(hc))
    x = res(d)
    r.record("company_check: data-only evidence -> R1/A4/P4 unknown, registry verdict kept, E1 points added",
             x.get("R1") == "unknown" and x.get("A4") == "unknown" and x.get("P4") == "unknown"
             and x.get("E1") == "pass" and d.get("verdict") == plain.get("verdict")
             and d.get("score") == plain.get("score") + 10, str(x) + str(d.get("verdict")) + str(d.get("score")))
    twice = check("201900002D", "--evidence", str(hc), "--evidence", str(hc))
    r.record("company_check: merging the same evidence twice does not duplicate items",
             len((twice.get("size") or {}).get("headcount") or []) == len((d.get("size") or {}).get("headcount") or [])
             == 1, json.dumps(twice.get("size"))[:400])
    extra = root.parent / "extra.csv"
    mc.write_text(extra, "uen,acra_entity_type_description,acra_no_of_officers,mcf_snapshot_date,"
                         "mcf_employee_count_declared,mcf_jobs,mcf_jobs_new_30d,web_domain,web_uen_verified\n"
                         "201900002D,Local Company,4,2026-11-12,25,3,1,example.com,false\n"
                         "202599999B,Local Company,1,2026-11-12,,,,,\n"
                         "202012345K,Local Company,5,2026-11-12,40,2,0,,\n")
    code, out, err = r.py("company_check.py", "batch", "--file", str(bulk), "--extra", str(extra), "--json", email=MEI)
    rows = _json(out) if out.strip().startswith("[") else []
    by = {x.get("uen"): x for x in rows}
    a, b = by.get("201900002D") or {}, by.get("202599999B") or {}
    r.record("company_check: --extra adds acra_* columns; MCF headcount with source; blanks stay blank",
             code == 0 and a.get("acra_no_of_officers") == "4" and a.get("employees") == "25"
             and "MyCareersFuture" in a.get("employees_source", "") and a.get("evidence_level") == "data"
             and a.get("mcf_jobs") == "3" and not b.get("employees") and b.get("evidence_level") == "registry"
             and b.get("acra_entity_type_description") == "Local Company", json.dumps([a, b])[:700] + err)
    w = by.get("202012345K") or {}
    r.record("company_check: --extra data is applied on top of a saved web report (level, date, link kept)",
             w.get("evidence_level") == "web" and w.get("employees") == "40"
             and "MyCareersFuture" in w.get("employees_source", "") and w.get("report", "").endswith(rep_md.name)
             and w.get("acra_no_of_officers") == "5", json.dumps(w)[:700])
    code, out, err = r.py("company_check.py", "batch", "--file", str(bulk), "--extra", str(extra), "--queue",
                          "--order", "score", email=MEI)
    allq = _json(out) if out.strip().startswith("[") else []
    code2, out2, _ = r.py("company_check.py", "batch", "--file", str(bulk), "--extra", str(extra), "--queue", "2",
                          "--order", "score", email=MEI)
    top2 = _json(out2) if out2.strip().startswith("[") else []
    r.record("company_check: --queue 2 --order score -> the two highest scores",
             code == 0 and code2 == 0 and len(top2) == 2 and [x["score"] for x in top2] ==
             sorted([x["score"] for x in allq], reverse=True)[:2], str(allq) + str(top2))
    code, out, err = r.py("company_check.py", "batch", "--file", str(bulk), "--extra", str(extra), "--save", email=MEI)
    try:
        with zipfile.ZipFile(xl) as z:
            wb = z.read("xl/workbook.xml").decode()
            two = wb.count("<sheet ") == 2 and "Sources" in wb and "acra_no_of_officers" in \
                z.read("xl/worksheets/sheet1.xml").decode()
    except (OSError, KeyError, zipfile.BadZipFile):
        two = False
    r.record("company_check: Excel has Companies + Sources sheets", code == 0 and two, out[-300:] + err)
    for f in (bulk, extra, stem.with_suffix(".csv"), stem.with_suffix(".json"), stem.with_suffix(".xlsx")):
        f.unlink(missing_ok=True)
    for f in (rep_md, rep_md.with_suffix(".json"), ev, bad, few, est, vj, lead_csv):
        f.unlink(missing_ok=True)


def t_company_analytics(r: Runner) -> None:
    """company_analytics.py on the fixture index built by t_company_check: data sections only (ADR-0009)."""
    def spec(*args: str) -> dict:
        return _json(r.py("company_analytics.py", *args, email=MEI)[1])

    def items(sp: dict, sid: str = "overview") -> dict:
        sec = (sp.get("sections") or {}).get(sid) or {}
        return {t["label"]: t["value"] for t in sec.get("items", [])} if sec.get("kind") == "metrics" else {}

    def kinds(sp: dict) -> set:
        return {x.get("kind") for x in (sp.get("sections") or {}).values()}

    sp = spec("segment", "--industry", "logistics")
    r.record("analytics: segment counts live companies in the industry",
             items(sp).get("Live companies") == 1 and kinds(sp) >= {"metrics", "series", "rows"}
             and sp.get("order", [None])[0] == "overview" and set(sp.get("order", [])) == set(sp.get("sections", {})),
             str(items(sp)))
    by_year = (sp.get("sections") or {}).get("by_year") or {}
    r.record("analytics: series carry a dimension, never a chart type",
             by_year.get("dimension") == "time" and "type" not in by_year and "kind" in by_year
             and not any(k in json.dumps(sp) for k in ('"donut"', '"hbar"', '"tone"')), str(by_year)[:200])
    sp = spec("segment", "--ssic", "70")
    r.record("analytics: shared-address share for the 21-company cluster", items(sp).get("Shared / virtual address") == 100.0,
             str(items(sp)))
    sp = spec("company", "202012345K")
    first = (sp.get("sections") or {}).get(sp.get("order", [""])[0]) or {}
    r.record("analytics: company view = company + peers", first.get("kind") == "company"
             and first.get("uen") == "202012345K" and bool(items(sp, "peers")), str(first)[:200])
    sp = spec("compare", "202012345K", "201811111A")
    comp = (sp.get("sections") or {}).get("compare") or {}
    r.record("analytics: compare lines up two companies", comp.get("kind") == "compare" and len(comp.get("companies", [])) == 2
             and comp["companies"][0]["verdict"] != comp["companies"][1]["verdict"], str(comp.get("companies")))
    sp = spec("book", "--file", str(r.root / "company-check" / "fixtures" / "acra" / "d_demo_acra.csv"))
    r.record("analytics: book over a list", items(sp).get("Companies checked") == 29, str(items(sp)))
    out_rel = "company-check/reports/insights-test.json"
    code, out, err = r.py("company_analytics.py", "segment", "--industry", "logistics", "--out", out_rel, email=MEI)
    page = r.root / out_rel
    saved = _json(mc.read_text(page)) if page.is_file() else {}
    r.record("analytics: --out saves the data file for the console", code == 0 and saved.get("sections")
             and "Open Data Licence" in saved.get("licence", "") and _json(out).get("data") == out_rel, (out + err)[-300:])
    page.unlink(missing_ok=True)
    code, _, _ = r.py("company_analytics.py", "segment", "--industry", "logistics", "--html", "x.html", email=MEI)
    r.record("analytics: --html and --cards are gone (views live in the console)", code == 2, f"exit {code}")


def t_classify(r: Runner) -> None:
    cases = {"Please remove me from your mailing list.": "unsubscribe",
             "Delivery Status Notification (Failure): address not found": "bounce",
             "I am out of the office until 10 Nov with limited access to email.": "out_of_office",
             "Could we do Thursday 10am? Send me an invite.": "meeting_request",
             "We already have a provider and are happy with them.": "objection",
             "Not now, maybe check back next quarter.": "not_now",
             "Sounds interesting, can you send more details?": "interested",
             "I'm not the right person, please contact our IT manager.": "wrong_person",
             "Thanks, nothing to add.": "not_now"}
    bad = []
    for text, want in cases.items():
        code, out, _ = r.py("classify_reply.py", "--text", text)
        got = _json(out).get("class")
        if got != want:
            bad.append(f"{want}->{got}")
    r.record("classify_reply: one case per class + cautious default", not bad, ", ".join(bad))
    csv_path = r.root / "evals" / "labeled_replies.csv"
    orig = mc.read_text(csv_path)
    rows = "".join(f"t{i},SG,en,\"{t}\",{c}\n" for i, (t, c) in enumerate(list(cases.items()) * 5))
    mc.write_text(csv_path, "id,market,lang,text,label\n" + rows)
    try:
        code, out, err = r.py("eval.py", "--json")
        st = {c["key"]: c for c in _json(out).get("checks", [])}
        r.record("eval: replies row live at 40+ rows", st.get("replies", {}).get("status") == "PASS",
                 str(st.get("replies")), out + err)
    finally:
        mc.write_text(csv_path, orig)


def t_suppress(r: Runner) -> None:
    con = r.root / "wiki" / "contacts" / "rachel-goh-harbourlight-foods.md"
    hl = r.root / "wiki" / "accounts" / "harbourlight-foods.md"
    sup = r.root / "wiki" / "suppression.csv"
    orig = {p: mc.read_text(p) for p in (con, hl, sup)}
    try:
        code, out, err = r.py("suppress.py", "--email", "Rachel@HarbourlightFoods.example", email=MEI)
        d = _json(out)
        rows = [x for x in mc.read_csv(sup) if x["value"] == "rachel@harbourlightfoods.example"]
        ok = code == 0 and d.get("added") and len(rows) == 1 and rows[0]["added_by"] == "mei" \
            and mc.read_page(con, r.root).meta.get("status") == "do_not_contact" \
            and mc.read_page(hl, r.root).meta.get("stage") == "do_not_contact"
        r.record("suppress: unsubscribe -> csv row, contact + account stopped", ok, str(d), out + err)
        code, out, _ = r.py("suppress.py", "--email", "rachel@harbourlightfoods.example", email=MEI)
        rows = [x for x in mc.read_csv(sup) if x["value"] == "rachel@harbourlightfoods.example"]
        r.record("suppress: idempotent", code == 0 and not _json(out).get("added") and len(rows) == 1)
        mc.write_text(r.root / "draft.txt", DRAFT_OK)
        mc.write_text(hl, orig[hl])
        code, out, _ = r.py("draft_check.py", "--account", "harbourlight-foods", "--contact",
                            "rachel-goh-harbourlight-foods", "--step", "reply", "--file", str(r.root / "draft.txt"),
                            email=MEI)
        fails = [c["check"] for c in _json(out).get("checks", []) if not c["ok"]]
        r.record("suppress: draft to the unsubscribed contact is refused", code == 1 and "suppression" in fails
                 and "status" in fails, str(fails))
    finally:
        for p, t in orig.items():
            mc.write_text(p, t)
        (r.root / "draft.txt").unlink(missing_ok=True)


def _pool_page(acc: str, **over) -> tuple[dict, str]:
    meta = {"type": "account", "id": acc, "name": acc.replace("-", " ").title(), "market": "SG",
            "domain": f"{acc}.example", "group": None, "owner": None, "allocated_on": None,
            "allocated_by": None, "claimed_on": None, "stage": "new", "industry": "fnb",
            "employees": 30, "region": "east", "score": 0.4, "tier": "C", "updated": "2026-11-01"}
    meta.update(over)
    return meta, f"# {meta['name']}\n## Snapshot\n## Signals\n## VAM notes\n"


def _team_repo(r: Runner) -> tuple[Runner, Runner, Path]:
    """A pushed seed repo with extra pool fixtures + a bare remote and two clones
    (mei, grace). Built once and shared by t_claim, t_allocate and t_claim_race."""
    if getattr(r, "_team", None):
        return r._team  # type: ignore[attr-defined]
    base = r.root.parent / "team"
    seed = base / "seed"
    setup(mc.repo_root(), seed)
    acc = seed / "wiki" / "accounts"
    fixtures = {f"pool-c-{i}": {} for i in range(1, 5)}
    fixtures.update({
        "pool-a-1": {"tier": "A", "score": 0.8},
        "pool-my-c": {"market": "MY", "region": "selangor"},
        "pool-supp": {"domain": "quietsupp.example"},
        "pool-west": {"region": "west"},
        "pool-dnc": {"stage": "do_not_contact"},
        "kopi-sister": {"tier": "B", "score": 0.6, "group": "Harbour Group"},
    })
    fixtures.update({f"race-{k}-{i}": {} for k in range(1, 5) for i in range(1, 4)})
    for a, over in fixtures.items():
        meta, body = _pool_page(a, **over)
        mc.write_page(acc / f"{a}.md", meta, body)
    mc.update_frontmatter(acc / "harbourlight-foods.md", {"group": "Harbour Group"})
    with open(seed / "wiki" / "suppression.csv", "a", encoding="utf-8", newline="") as fh:
        fh.write("quietsupp.example,domain,unsubscribe,grace,2026-11-01\n")
    for p in (seed / "log" / "allocation").glob("*"):
        p.unlink()
    mc.run_git(["add", "-A"], cwd=seed)
    mc.run_git(["commit", "-qm", "seed"], cwd=seed)
    remote = base / "remote.git"
    remote.mkdir(parents=True)
    git_init(remote, bare=True)
    mc.run_git(["remote", "add", "origin", str(remote)], cwd=seed)
    mc.run_git(["push", "-qu", "origin", "main"], cwd=seed)
    clones = []
    for who, email in (("mei", MEI), ("grace", GRACE)):
        path = base / who
        mc.run_git(["clone", "-q", str(remote), str(path)], cwd=base)
        for k, v in (("user.name", who), ("user.email", email), ("commit.gpgsign", "false"),
                     ("core.autocrlf", "false"), ("pull.rebase", "true")):
            mc.run_git(["config", k, v], cwd=path)
        clones.append(Runner(path, r.verbose))
    r._team = (clones[0], clones[1], remote)  # type: ignore[attr-defined]
    return r._team  # type: ignore[attr-defined]


def _owner(rr: Runner, acc: str) -> dict:
    page = mc.read_page(rr.root / "wiki" / "accounts" / f"{acc}.md", rr.root)
    return (page.meta if page else None) or {}


def t_claim(r: Runner) -> None:
    mei, grace, remote = _team_repo(r)
    ok_all = True

    def run(rr, email, *args):
        code, out, err = rr.py("claim.py", *args, "--json", email=email)
        return code, _json(out), out + err

    code, d, out = run(mei, MEI, "pool-c-1")
    m = _owner(mei, "pool-c-1")
    _, rlog, _ = r.git("log", "-1", "--format=%s", "main", cwd=remote)
    ok = code == 0 and m.get("owner") == "mei" and str(m.get("claimed_on")) == TODAY \
        and d.get("pushed") is True and "claim pool-c-1" in rlog
    ok_all &= r.record("claim: self-claim tier C, pushed", ok, f"exit {code}", out)
    for acc, expect, label in (("pool-a-1", "tier A", "tier A refused"),
                               ("pool-my-c", "not live", "non-live market refused"),
                               ("pool-supp", "suppressed", "suppressed domain refused"),
                               ("pool-west", "region west", "outside territory refused"),
                               ("pool-dnc", "do_not_contact", "do_not_contact refused")):
        code, d, out = run(mei, MEI, acc)
        rej = (d.get("rejected") or [{}])[0].get("reason", "")
        r.record(f"claim: {label}", code == 2 and expect in rej and not _owner(mei, acc).get("owner"),
                 rej[:60], out)
    code, d, out = run(mei, MEI, "--assign", "mei", "pool-c-2")
    r.record("claim: rep cannot --assign", code == 2 and "only the manager" in out, f"exit {code}", out)
    code, d, out = run(grace, GRACE, "pool-c-1")
    r.record("claim: owned account cannot be claimed again",
             code == 2 and "already owned by mei" in out, f"exit {code}", out)
    code, d, out = run(mei, MEI, "--release", "pool-c-1")
    r.record("claim: owner releases", code == 0 and not _owner(mei, "pool-c-1").get("owner"), f"exit {code}", out)
    code, d, out = run(grace, GRACE, "--assign", "mei", "pool-a-1")
    m = _owner(grace, "pool-a-1")
    r.record("claim: manager --assign tier A", code == 0 and m.get("owner") == "mei"
             and m.get("allocated_by") == "grace", f"exit {code}", out)
    code, d, out = run(grace, GRACE, "--reassign", "mei", "arun", "pool-a-1")
    r.record("claim: --reassign refuses a rep outside the market",
             code == 2 and "does not cover SG" in out and _owner(grace, "pool-a-1").get("owner") == "mei",
             f"exit {code}", out)
    code, d, out = run(grace, GRACE, "--reassign", "mei", "grace", "pool-a-1")
    r.record("claim: --reassign to a fitting rep", code == 0 and _owner(grace, "pool-a-1").get("owner") == "grace",
             f"exit {code}", out)
    code, out, err = mei.py("claim.py", "--suggest", "0", "--json", email=MEI)
    try:
        sug = {x["account"] for x in json.loads(out)}
    except Exception:  # noqa: BLE001
        sug = set()
    r.record("claim: --suggest lists only claimable tier C", code == 0 and "pool-c-2" in sug
             and not sug & {"pool-a-1", "pool-my-c", "pool-supp", "pool-west", "pool-dnc", "kopi-sister"},
             f"{len(sug)} suggested", out + err)


def t_claim_race(r: Runner) -> None:
    """Two clones claim the same accounts at the same moment; prove no double claims."""
    mei, grace, remote = _team_repo(r)
    won: dict[str, list[str]] = {}
    lost_ok = True
    for k in range(1, 5):
        accs = [f"race-{k}-{i}" for i in range(1, 4)]
        procs = []
        # Both pass the check before either pushes; who pushes first alternates.
        for rr, email in ((mei, MEI), (grace, GRACE)):
            rr.git("pull", "-q", "--rebase")
            first = (rr is mei) == (k % 2 == 1)
            env = rr.env(email, MAMA_CLAIM_TEST_PAUSE="1.0" if first else "2.0")
            procs.append((rr, subprocess.Popen(
                [sys.executable, str(rr.root / "scripts" / "claim.py"), *accs, "--json"],
                cwd=str(rr.root), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8")))
        for rr, p in procs:
            out, err = p.communicate(timeout=300)
            d = _json(out)
            who = "mei" if rr is mei else "grace"
            for o in d.get("applied") or []:
                won.setdefault(o["account"], []).append(who)
            for x in d.get("rejected") or []:
                lost_ok &= x["reason"].startswith("already owned by")
    # Truth from the remote: one owner each, set by exactly one commit.
    check = r.root.parent / "team" / "check"
    if check.exists():
        _rmtree(check)
    mc.run_git(["clone", "-q", str(remote), str(check)], cwd=r.root.parent)
    doubles, owners, sets = [], {}, {}
    for k in range(1, 5):
        for i in range(1, 4):
            a = f"race-{k}-{i}"
            meta = mc.read_page(check / "wiki" / "accounts" / f"{a}.md", check).meta or {}
            owners[a] = mc.norm(meta.get("owner"))
            _, log, _ = mc.run_git(["log", "-p", "--format=", "--", f"wiki/accounts/{a}.md"], cwd=check)
            sets[a] = sum(1 for ln in log.splitlines() if ln.startswith("+owner: ") and ln[8:].strip())
            if len(won.get(a, [])) != 1 or sets[a] != 1 or not owners[a] or won[a][0] != owners[a]:
                doubles.append(a)
    winners = {w for v in won.values() for w in v}
    r.record("claim race: 12 contested accounts, zero double claims", not doubles and lost_ok,
             f"doubles {doubles}; claims per account {sets}")
    r.record("claim race: both clones won some (race was real)", winners == {"mei", "grace"},
             f"winners {sorted(winners)}")


def t_allocate(r: Runner) -> None:
    mei, grace, remote = _team_repo(r)
    grace.git("pull", "-q", "--rebase")
    code, out, err = grace.py("allocate.py", "--json", email=GRACE)
    d = _json(out)
    rows = d.get("rows") or []
    by = {x["account"]: x for x in rows}
    held = {u["account"]: u["reason"] for u in d.get("unassigned") or []}
    count = {}
    for x in rows:
        count[x["rep"]] = count.get(x["rep"], 0) + 1
    ok = code == 0 and rows and all(c["ok"] for c in d.get("checks") or [{"ok": False}]) \
        and all(x["reason"] for x in rows) \
        and by.get("kopi-sister", {}).get("rep") == "mei" and "same group" in by["kopi-sister"]["reason"] \
        and "pool-my-c" not in by and "not live" in held.get("pool-my-c", "") \
        and "pool-supp" not in by and "pool-dnc" not in by \
        and by.get("pool-west", {}).get("rep") in (None, "grace") \
        and not any(x["rep"] == "arun" for x in rows) and count.get("grace", 0) <= 5 \
        and count.get("mei", 0) <= 15 and (d.get("path") or "").startswith("log/allocation/")
    r.record("allocate: constraints, continuity, quota, reasons", bool(ok),
             f"exit {code}, {len(rows)} rows", out + err)
    md_path = grace.root / d.get("path", "x")
    data = _json(mc.read_text(md_path.with_suffix(".json"))) if md_path.with_suffix(".json").is_file() else {}
    page0 = mc.read_page(md_path, grace.root) if md_path.is_file() else None
    body = page0.body if page0 else ""
    ok = len(data.get("rows") or []) == len(rows) and data.get("checks") and "reps" in data \
        and "## Rows" not in body and "| # |" not in body and d.get("data") == mc.rel_posix(md_path.with_suffix(".json"), grace.root)
    r.record("allocate: proposal data in .json, .md is a short record", bool(ok), str(d.get("data")), body[:400])
    code, out, err = mei.py("allocate.py", "--dry-run", email=MEI)
    r.record("allocate: rep is refused", code == 1 and "manager" in out, f"exit {code}", out + err)
    code, out, err = grace.py("allocate.py", "--approve", "all", "--except", "1", "--json", email=GRACE)
    a = _json(out)
    page = mc.read_page(grace.root / d.get("path", "x"), grace.root)
    first = next((x for x in rows if x["row"] == 1), {})
    ok = code == 0 and a.get("status") == "partial" and len(a.get("applied") or []) == len(rows) - 1 \
        and all(_owner(grace, x["account"]).get("owner") == x["rep"] for x in rows if x["row"] != 1) \
        and not _owner(grace, first.get("account", "x")).get("owner") \
        and page is not None and mc.norm(page.meta.get("status")) == "partial" and "## Decisions" in page.body
    r.record("allocate: --approve all --except 1 assigns the rest", bool(ok), f"exit {code}", out + err)
    code, out, err = grace.py("allocate.py", "--approve", "all", email=GRACE)
    r.record("allocate: a decided proposal can't be approved twice", code == 1 and "already" in out,
             f"exit {code}", out + err)


def t_weekly(r: Runner) -> None:
    code, out, err = r.py("weekly.py", "--json", email=GRACE)
    d = _json(out)
    ok = code == 0 and d.get("week") == "2026-W45" and d["calibration"]["verdict"] == "insufficient" \
        and d["metrics"]["week"]["total"]["reply_rate"] == "insufficient data"
    r.record("weekly: demo -> insufficient data, W45", ok, str(d.get("calibration")), out + err)
    acc_dir, touches = r.root / "wiki" / "accounts", r.root / "log" / "touches.csv"
    orig = mc.read_text(touches)
    made = []
    try:
        for tier in ("A", "C"):
            for i in range(20):
                acc = f"cal-{tier.lower()}-{i}"
                meta, body = _pool_page(acc, tier=tier, owner="mei", stage="contacted")
                mc.write_page(acc_dir / f"{acc}.md", meta, body)
                made.append(acc_dir / f"{acc}.md")
                mc.append_csv(touches, {"ts": "2026-11-02 10:00", "rep": "mei", "account": acc, "channel": "email",
                                        "step": "first", "status": "sent"}, mc.TOUCH_FIELDS)
                if i < 4:
                    mc.append_csv(touches, {"ts": "2026-11-03 10:00", "rep": "mei", "account": acc,
                                            "channel": "meeting", "step": "meeting", "status": "meeting_held"},
                                  mc.TOUCH_FIELDS)
        code, out, err = r.py("weekly.py", "--json", "--week", "2026-W45", email=GRACE)
        d = _json(out)
        c = d.get("calibration", {})
        ok = code == 0 and c.get("verdict") == "propose" and (c.get("lift_a_over_c") or 9) < 2 \
            and c["tiers"]["C"] == {"contacted": 20, "meetings": 4, "meeting_rate": 0.2}
        r.record("weekly: tier A < 2x tier C (n>=20) -> propose", ok, str(c), out + err)
        code, out, _ = r.py("weekly.py", "--week", "bad")
        r.record("weekly: bad --week refused", code == 1)
        code, out, err = r.py("weekly.py", "--week", "2026-W45", "--save", email=GRACE)
        saved = r.root / "log" / "weekly" / "2026-W45.json"
        d = _json(out)
        ok = code == 0 and d.get("week") == "2026-W45" and d.get("data") == "log/weekly/2026-W45.json" \
            and saved.is_file() and _json(mc.read_text(saved)).get("calibration", {}).get("verdict") == "propose"
        r.record("weekly: JSON by default, --save writes log/weekly/<week>.json", ok, f"exit {code}", out[:300] + err)
        saved.unlink(missing_ok=True)
    finally:
        mc.write_text(touches, orig)
        for p in made:
            p.unlink(missing_ok=True)


def t_crm_update(r: Runner) -> None:
    hl = r.root / "wiki" / "accounts" / "harbourlight-foods.md"
    touches = r.root / "log" / "touches.csv"
    crm = r.root / "log" / "crm-updates" / f"{TODAY}.csv"
    orig = {p: mc.read_text(p) for p in (hl, touches)}
    try:
        mc.update_frontmatter(hl, {"stage": "handed_over", "next_action": "Pilot scoping call",
                                   "next_action_due": "2026-11-12"})
        args = ("--id", "harbourlight-foods", "--notes", "2-site pilot, decision by 30 Nov", "--products", "it-care")
        code, out, err = r.py("crm_update.py", *args, email=MEI)
        rows = mc.read_csv(crm)
        header = mc.read_text(crm).splitlines()[0] if crm.is_file() else ""
        ok = code == 0 and header == "Account Name,Stage,Next Step,Owner Email,Notes" and len(rows) == 1 \
            and rows[0]["Stage"] == "handed_over" and rows[0]["Next Step"] == "Pilot scoping call by 2026-11-12" \
            and rows[0]["Owner Email"] == MEI and rows[0]["Notes"] == "2-site pilot, decision by 30 Nov" \
            and mc.load_touches(r.root)[-1]["status"] == "meeting_held"
        r.record("crm_update: mapped header, quoted row, meeting touch", ok, header, out + err)
        code, out, _ = r.py("crm_update.py", *args, email=ARUN)
        r.record("crm_update: another rep's account refused", code == 1 and "Refused" in out
                 and len(mc.read_csv(crm)) == 1, out)
        code, out, _ = r.py("crm_update.py", "--id", "harbourlight-foods", "--notes", "x", "--products", "bogus",
                            email=MEI)
        r.record("crm_update: unknown product refused (rule 4)", code == 1 and "bogus" in out, out)
    finally:
        for p, text in orig.items():
            mc.write_text(p, text)
        crm.unlink(missing_ok=True)


def t_appointments(r: Runner) -> None:
    """appointments.py (book, refuse, warn, lifecycle, scoping) and the calendar JSON from build_books."""
    root = r.root
    apts, touches, log = root / "log" / "appointments.csv", root / "log" / "touches.csv", root / "wiki" / "log.md"
    tmp_contact = root / "wiki" / "contacts" / "opt-out-harbourlight-foods.md"
    orig = {pth: (mc.read_text(pth) if pth.is_file() else None) for pth in (apts, touches, log)}

    def apt(*args: str, email: str = MEI) -> tuple[int, dict, str]:
        code, out, err = r.py("appointments.py", *args, "--json", email=email)
        return code, _json(out), out + err

    def booked_touches(ref: str) -> list[dict]:
        return [t for t in mc.load_touches(root) if t.get("ref") == ref and t.get("status") == "meeting_booked"]

    try:
        code, d, out = apt("add", "--account", "harbourlight-foods", "--start", "2026-11-05 14:00", "--minutes", "45",
                           "--contact", "rachel-goh-harbourlight-foods", "--title", "Pilot scoping", "--status", "confirmed")
        aid = d.get("id", "")
        ok = code == 0 and aid.startswith("apt-20261105-harbourlight-foods") and d.get("starts") == "2026-11-05T14:00:00+08:00" \
            and d.get("ends") == "2026-11-05T14:45:00+08:00" and len(booked_touches(aid)) == 1 \
            and f"appointment | mei | accounts/harbourlight-foods" in mc.read_text(log) and not d.get("warnings")
        r.record("appointments: owner books in the market time zone; touch + log line", ok, str(d)[:200], out)

        code, _, out = apt("add", "--account", "harbourlight-foods", "--start", "2026-11-06 10:00", email=ARUN)
        r.record("appointments: another rep's account refused (rules 6, 16)", code == 1 and "Refused" in out, out[-200:])
        code, d2, out = apt("add", "--account", "harbourlight-foods", "--start", "2026-11-06 10:00", email=GRACE)
        r.record("appointments: the manager may book", code == 0 and d2.get("rep") == "mei", out[-200:])
        code, _, out = apt("add", "--account", "harbourlight-foods", "--start", "2026-11-06 11:00", "--contact", "nobody-harbourlight-foods")
        r.record("appointments: unknown contact refused (rule 5)", code == 1 and "Refused" in out, out[-200:])
        mc.write_page(tmp_contact, {"type": "contact", "id": "opt-out-harbourlight-foods", "name": "Opt Out",
                                    "account": "harbourlight-foods", "email": "optout@quietharbour.example", "status": "active"}, "")
        code, _, out = apt("add", "--account", "harbourlight-foods", "--start", "2026-11-06 12:00", "--contact", "opt-out-harbourlight-foods")
        r.record("appointments: suppressed contact refused (rule 2)", code == 1 and "suppress" in out.lower(), out[-200:])

        _, d3, _ = apt("add", "--account", "harbourlight-foods", "--start", "2026-11-09 10:00")
        _, d4, _ = apt("add", "--account", "harbourlight-foods", "--start", "2026-11-05 14:30", "--minutes", "30")
        _, d5, _ = apt("add", "--account", "nimbus-clinics", "--start", "2026-11-10 21:00")
        w = lambda x: " ".join(x.get("warnings") or []).lower()
        r.record("appointments: holiday, overlap and after-hours warn but book",
                 "holiday" in w(d3) and "overlap" in w(d4) and "outside" in w(d5) and all(x.get("id") for x in (d3, d4, d5)),
                 str([d3.get("warnings"), d4.get("warnings"), d5.get("warnings")])[:300])

        code, t, out = apt("add", "--account", "nimbus-clinics", "--start", "2026-11-12 10:00", "--status", "tentative", "--kind", "demo")
        tid = t.get("id", "")
        none_yet = len(booked_touches(tid)) == 0
        code, c, _ = apt("confirm", tid)
        r.record("appointments: tentative writes no touch; confirm writes one",
                 none_yet and code == 0 and c.get("status") == "confirmed" and len(booked_touches(tid)) == 1, out[-200:])
        code, rs, _ = apt("reschedule", tid, "--start", "2026-11-13 15:00")
        hist = [x for x in mc.read_csv(apts) if x.get("id") == tid]
        cur = mc.load_appointments(root).get(tid, {})
        r.record("appointments: reschedule appends; latest row wins",
                 code == 0 and len(hist) == 3 and cur.get("starts") == "2026-11-13T15:00:00+08:00" and cur.get("status") == "rescheduled",
                 str(cur)[:200])
        code, cx, _ = apt("cancel", d5.get("id", "x"), "--reason", "client asked")
        n_before = len(mc.load_touches(root))
        code2, h, _ = apt("held", aid)
        r.record("appointments: cancel and held; held adds no touch (crm_update does)",
                 code == 0 and cx.get("status") == "cancelled" and code2 == 0 and h.get("status") == "held"
                 and len(mc.load_touches(root)) == n_before, str([cx.get("status"), h.get("status")]))
        code, _, out = apt("cancel", "apt-nope")
        r.record("appointments: unknown id refused", code == 1 and "Refused" in out, out[-120:])

        _, mine, _ = apt("list")
        _, arun_list, _ = apt("list", email=ARUN)
        _, everyone, _ = apt("list", "--rep", "all", email=GRACE)
        ok = mine.get("items") and all(x["rep"] == "mei" for x in mine["items"]) and arun_list.get("items") == [] \
            and len(everyone.get("items") or []) == len(mine["items"])
        _, sneaky, out = apt("list", "--rep", "all", email=ARUN)
        r.record("appointments: list is scoped (rule 16); only the manager sees all",
                 bool(ok) and sneaky.get("items") == [], f"{len(mine.get('items') or [])} mine, {len(everyone.get('items') or [])} all")

        code, out, err = r.py("build_books.py")
        books = root / "wiki" / "books"
        cal = _json(mc.read_text(books / "mei.calendar.json")) if (books / "mei.calendar.json").is_file() else {}
        kinds = {(x.get("kind"), (x.get("account") or {}).get("id") if isinstance(x.get("account"), dict) else x.get("title")) for x in cal.get("items") or []}
        ok = ("meeting", "harbourlight-foods") in kinds and ("followup", "harbourlight-foods") in kinds \
            and ("renewal", "nimbus-clinics") in kinds and any(k == "holiday" for k, _ in kinds) \
            and (cal.get("next_up") or {}).get("id") and (cal.get("markets") or {}).get("SG", {}).get("send_windows")
        r.record("calendar: rep JSON has meetings, follow-ups, renewals, holidays, next up, windows", bool(ok),
                 str(sorted(k for k in kinds if k[0]))[:300])
        team = _json(mc.read_text(books / "team.calendar.json")) if (books / "team.calendar.json").is_file() else {}
        arun_cal = _json(mc.read_text(books / "arun.calendar.json")) if (books / "arun.calendar.json").is_file() else {}
        r.record("calendar: team JSON has load by rep and day; reps see only their own",
                 bool(team.get("by_rep_day", {}).get("mei")) and not any((x.get("account") or {}).get("id") == "harbourlight-foods"
                                                                          for x in arun_cal.get("items") or [] if isinstance(x.get("account"), dict)),
                 str(team.get("by_rep_day"))[:200])
        r.py("build_books.py")
        r.record("calendar: rebuilding keeps the calendar files", (books / "mei.calendar.json").is_file() and (books / "team.calendar.json").is_file())

        code, out, err = r.py("eval.py", "--json")
        st = {c["key"]: c["status"] for c in _json(out).get("checks", [])}
        mc.append_csv(apts, {"ts": "2026-11-03 09:00", "id": "apt-20261120-harbourlight-foods-9", "rep": "arun", "account": "harbourlight-foods",
                             "kind": "meeting", "title": "x", "starts": "2026-11-20T10:00:00+08:00", "ends": "2026-11-20T11:00:00+08:00",
                             "tz": "Asia/Singapore", "status": "confirmed", "source": "rep", "by": "arun"}, mc.APPOINTMENT_FIELDS)
        code2, out2, _ = r.py("eval.py", "--json")
        st2 = {c["key"]: c["status"] for c in _json(out2).get("checks", [])}
        r.record("eval: appointments pass, then a row for someone else's account fails",
                 st.get("appointments") == "PASS" and st2.get("appointments") == "FAIL" and code2 == 1, str((st.get("appointments"), st2.get("appointments"))))
    finally:
        for pth, text in orig.items():
            if text is None:
                pth.unlink(missing_ok=True)
            else:
                mc.write_text(pth, text)
        tmp_contact.unlink(missing_ok=True)


EVENTS_FIXTURE = {"items": [
    {"summary": "Dentist (private)", "attendees": [{"email": "me@home.example"}], "description": "x", "location": "Clinic",
     "start": {"dateTime": "2026-11-05T09:00:00+08:00"}, "end": {"dateTime": "2026-11-05T10:00:00+08:00"}},
    {"summary": "Team sync", "start": {"dateTime": "2026-11-05T09:30:00+08:00"}, "end": {"dateTime": "2026-11-05T10:30:00+08:00"}},
    {"summary": "Declined thing", "attendees": [{"self": True, "responseStatus": "declined"}],
     "start": {"dateTime": "2026-11-06T15:00:00+08:00"}, "end": {"dateTime": "2026-11-06T16:00:00+08:00"}},
    {"summary": "Public holiday (free)", "transparency": "transparent", "start": {"date": "2026-11-09"}, "end": {"date": "2026-11-10"}},
    {"summary": "Offsite", "start": {"dateTime": "2026-11-12T13:00:00+08:00"}, "end": {"dateTime": "2026-11-12T17:00:00+08:00"}},
]}
FREEBUSY_FIXTURE = {"calendars": {"primary": {"busy": [{"start": "2026-11-10T02:00:00Z", "end": "2026-11-10T03:00:00Z"}]}}}


def t_busy(r: Runner) -> None:
    """busy_import.py (Google Calendar busy blocks, rule 8) and their use in the calendar and appointments."""
    root = r.root
    log, apts, touches = root / "wiki" / "log.md", root / "log" / "appointments.csv", root / "log" / "touches.csv"
    orig = {pth: (mc.read_text(pth) if pth.is_file() else None) for pth in (log, apts, touches)}
    cal_dir = root / "raw" / "calendar"
    ev, fb = root.parent / "events.json", root.parent / "freebusy.json"
    mc.write_text(ev, json.dumps(EVENTS_FIXTURE))
    mc.write_text(fb, json.dumps(FREEBUSY_FIXTURE))
    planted = cal_dir / "mei" / "2026-11-01-0900.json"
    try:
        code, out, _ = r.py("busy_import.py", "--file", str(ev), "--json", email=MEI)
        r.record("busy: import without --approved is refused", code == 1 and "Refused" in out, out[-160:])
        code, out, _ = r.py("busy_import.py", "--file", str(ev), "--approved", "--json", email="nobody@example.com")
        r.record("busy: unknown user refused", code == 1 and "Refused" in out, out[-160:])

        code, out, err = r.py("busy_import.py", "--file", str(ev), "--approved", "--json", email=MEI)
        d = _json(out)
        path = root / d.get("file", "nope")
        text = mc.read_text(path) if path.is_file() else ""
        saved = _json(text)
        blocks = saved.get("busy") or []
        ok = code == 0 and path.is_file() and str(d.get("file", "")).startswith("raw/calendar/mei/") \
            and blocks == [{"start": "2026-11-05T09:00:00+08:00", "end": "2026-11-05T10:30:00+08:00"},
                           {"start": "2026-11-12T13:00:00+08:00", "end": "2026-11-12T17:00:00+08:00"}] \
            and not any(w in text for w in ("Dentist", "summary", "attendees", "Clinic", "description", "home.example")) \
            and {"summary", "attendees", "description", "location"} <= set(d.get("dropped_fields") or []) \
            and saved.get("approved_by") == "mei" and "calendar | mei | raw/calendar/mei/" in mc.read_text(log)
        r.record("busy: events become merged start/end blocks; titles and attendees never stored", ok, str(blocks)[:200], out + err)

        mc.write_text(planted, "{}")  # an older file: the newest import must win
        code, out, _ = r.py("busy_import.py", "--file", str(fb), "--approved", "--json", email=MEI)
        d2 = _json(out)
        latest = mc.load_busy(root, "mei")
        r.record("busy: free/busy shape imports; a new file each time; the latest wins",
                 code == 0 and d2.get("file") != d.get("file") and latest == [{"start": "2026-11-10T10:00:00+08:00", "end": "2026-11-10T11:00:00+08:00"}],
                 str(latest))
        planted.unlink(missing_ok=True)

        r.py("build_books.py")
        books = root / "wiki" / "books"
        cal = _json(mc.read_text(books / "mei.calendar.json")) if (books / "mei.calendar.json").is_file() else {}
        team = _json(mc.read_text(books / "team.calendar.json")) if (books / "team.calendar.json").is_file() else {}
        busy_mine = [x for x in cal.get("items") or [] if x.get("kind") == "busy"]
        busy_team = [x for x in team.get("items") or [] if x.get("kind") == "busy" and x.get("rep") == "mei"]
        r.record("busy: calendar JSON shows anonymous busy blocks (mine and team)",
                 len(busy_mine) == 1 and busy_mine[0].get("title") == "Busy" and not busy_mine[0].get("live") and len(busy_team) == 1,
                 str(busy_mine)[:200])

        code, out, _ = r.py("appointments.py", "add", "--account", "harbourlight-foods", "--start", "2026-11-10 10:30", "--json", email=MEI)
        r.record("busy: booking over a busy block warns", code == 0 and "busy block" in " ".join(_json(out).get("warnings") or []), out[-200:])

        bad = cal_dir / "mei" / "2026-11-02-0800.json"
        mc.write_text(bad, json.dumps({"type": "busy", "rep": "mei", "busy": [{"start": "2026-11-11T09:00:00+08:00", "end": "2026-11-11T10:00:00+08:00", "summary": "Doctor"}]}))
        code, out, _ = r.py("lint.py", "--json")
        errs = {(i["check"], i["path"]) for i in _json(out).get("items", []) if i["level"] == "error"}
        r.record("busy: lint errors on a calendar file that keeps event details (rule 8)",
                 code == 1 and ("calendar", "raw/calendar/mei/2026-11-02-0800.json") in errs, str(errs)[:200])
        bad.unlink(missing_ok=True)
    finally:
        for pth, text in orig.items():
            if text is None:
                pth.unlink(missing_ok=True)
            else:
                mc.write_text(pth, text)
        _rmtree(cal_dir) if cal_dir.exists() else None
        for f in (ev, fb):
            f.unlink(missing_ok=True)


VOICE_SCRIPT = """scripts:
  t-sg:
    status: approved
    markets: [SG]
    language: en
    parts:
      greeting: Hello, this is an automated call from Demo Co about IT care for small offices.
      menu: Press 1 if interested, 2 to be called back, 3 if we have the wrong person, or press 9 or say stop.
      interested: Thank you, our team will call you. Goodbye.
      callback: We will call you back another day. Goodbye.
      wrong_person: Sorry to have troubled you. Goodbye.
      stop: You will not be called again. Goodbye.
      no_input: Sorry, we did not catch that.
      goodbye: Thank you. Goodbye.
"""


def t_voice(r: Runner) -> None:
    """phone_check.py and call.py on the fake transport (ADR-0011)."""
    root = r.root
    import phone_check as pck
    import guard as gd
    cl = pck.classify
    r.record("voice: phone_check tidies SG/MY/IN/other numbers and their line types",
             cl("+65 6265 0506")["line_type"] == "landline" and cl("9123 4567")["e164"] == "+6591234567"
             and cl("9123 4567")["line_type"] == "mobile" and cl("03-2161 1234")["market"] == "MY"
             and cl("+91 98200 12345")["market"] == "IN" and cl("1800 123 4567")["line_type"] == "toll_free"
             and cl("6265 0506 / 9123 4567")["e164"] == "+6562650506" and cl("+44 20 7946 0958")["market"] == "OTHER",
             str([cl(x)["e164"] for x in ("+65 6265 0506", "03-2161 1234")]))
    r.record("voice: phone_check fails junk and bad numbers with a reason",
             cl("99999999")["fail_reason"] == "Placeholder number" and cl("5123 4567")["valid"] == "N"
             and cl("912345")["valid"] == "N" and cl("91119999")["valid"] == "Y")
    r.record("voice: guard blocks Twilio credential pairs and secrets",
             bool(gd.SECRET_RE.search("AC" + "a1" * 16 + ":" + "b2" * 16))
             and bool(gd.SECRET_RE.search('"api_key_secret": "' + "x" * 32 + '"'))
             and not gd.SECRET_RE.search("hash " + "c3" * 16))
    keep = [root / "knowledge" / "voice.yaml", root / "knowledge" / "voice_scripts.yaml", root / "wiki" / "suppression.csv",
            root / "wiki" / "log.md"]
    orig = {p_: mc.read_text(p_) for p_ in keep if p_.is_file()}
    cfg_dir = root.parent / "voice-config"
    data = root.parent / "voice-in"
    data.mkdir(exist_ok=True)

    def vp(script: str, *args: str, email: str = GRACE, now: str = "2026-11-03 10:30", **extra) -> tuple[int, str]:
        env = r.env(email, MAMA_VOICE_TRANSPORT="fake", MAMA_NOW=now, MAMA_CONFIG_DIR=str(cfg_dir), **extra)
        proc = subprocess.run([sys.executable, str(root / "scripts" / script), *args], cwd=str(root),
                              capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=300)
        return proc.returncode, proc.stdout + proc.stderr

    try:
        # numbers: last digit drives the fake outcome (1 interested, 4 machine, 9 stop, 0 no answer …)
        nums = ["9123 4561", "9123 4562", "9123 4564", "9123 4569", "9123 4560", "6123 4563", "+91 98200 12341",
                "9123 4568", "9555 0001", "8123 4561"]
        rows = "uen,name,phone\n" + "".join(f"2020{i:05d}A,Co {i},{n}\n" for i, n in enumerate(nums))
        rows += "".join(f"2021{i:05d}B,Shared {i},6999 0000\n" for i in range(10))
        src = data / "leads.csv"
        mc.write_text(src, rows)
        code, out = vp("phone_check.py", "batch", "--file", str(src), "--out-dir", str(root / "notes-out"))
        r.record("voice: phone_check refuses an output folder inside the repo that git would commit",
                 code == 1 and "Refused" in out, out[-300:])
        code, out = vp("phone_check.py", "batch", "--file", str(src), "--out-dir", str(data / "pc"), "--lookup", "--json")
        res = _json(out)
        checked = data / "pc" / "leads_phone_checked.csv"
        crow = mc.read_csv(checked) if checked.is_file() else []
        r.record("voice: phone_check batch adds Y/N, reason, E.164, market and line type; shared number -> N",
                 code == 0 and len(crow) == 20 and crow[0]["phone_valid"] == "Y" and crow[0]["phone_e164"] == "+6591234561"
                 and all(x["phone_valid"] == "N" and x["phone_fail_reason"].startswith("Shared number") for x in crow[10:])
                 and res.get("columns", {}).get("phone", {}).get("N") == 10, out[-400:])
        # calling off -> run refused; preview still works
        mc.write_text(root / "knowledge" / "voice_scripts.yaml", VOICE_SCRIPT)
        conf = mc.read_text(root / "knowledge" / "voice.yaml").replace("voice: null", "voice: demo-voice")
        mc.write_text(root / "knowledge" / "voice.yaml", conf)
        code, out = vp("call.py", "render", email=MEI)
        r.record("voice: render and deploy are for the manager", code == 1 and "manager" in out, out[-200:])
        code, out = vp("call.py", "render", "--json")
        code2, out2 = vp("call.py", "deploy", "--json")
        dep = _json(out2)
        r.record("voice: render makes audio once per script; deploy records the script hash",
                 code == 0 and code2 == 0 and dep.get("deployment", {}).get("scripts", {}).get("t-sg"), out2[-300:])
        code, out = vp("call.py", "render", "--json")
        r.record("voice: render again leaves unchanged scripts alone",
                 '"unchanged"' in out, out[-200:])
        dnc = data / "dnc.csv"
        mc.write_text(dnc, "Number,No Voice Call\n" + "".join(f"{n},{'Y' if n == '8123 4561' else 'N'}\n"
                                                              for n in nums if not n.startswith(("+91", "9555"))))
        code, out = vp("call.py", "dnc-import", "--file", str(dnc), "--checked-on", "2026-11-01", "--json")
        r.record("voice: DNC results are added to raw/dnc/ by the manager", code == 0 and _json(out).get("numbers") == 8,
                 out[-200:])
        mc.append_csv(root / "wiki" / "suppression.csv", {"value": "+6591234568", "type": "phone", "reason": "test",
                                                          "added_by": "grace", "added_on": "2026-11-01"},
                      ("value", "type", "reason", "added_by", "added_on"))
        code, out = vp("call.py", "preview", "--script", "t-sg", "--list", str(checked), "--json", email=MEI)
        r.record("voice: a list campaign is the manager's", code == 1 and "manager" in out, out[-200:])
        code, out = vp("call.py", "preview", "--script", "t-sg", "--list", str(checked), "--json")
        pv = _json(out)
        sk = pv.get("skipped", {})
        r.record("voice: preview drops India, suppressed, no-DNC, DNC-registered and failed numbers",
                 code == 0 and pv.get("eligible") == 6 and any("Indian" in k for k in sk) and sk.get("suppressed number") == 1
                 and sk.get("no DNC Registry result") == 1 and sk.get("on the DNC No Voice Call register") == 1
                 and sk.get("failed phone check") == 10, json.dumps(sk))
        cid = pv.get("id", "")
        code, out = vp("call.py", "run", cid, "--json")
        r.record("voice: run refused while calling is off", code == 1 and "switched off" in out, out[-200:])
        mc.write_text(root / "knowledge" / "voice.yaml", conf.replace("enabled: false", "enabled: true"))
        code, out = vp("call.py", "run", cid, "--json", MAMA_RUNNER="1")
        r.record("voice: the nightly runner never calls", code == 1 and "runner" in out, out[-200:])
        code, out = vp("call.py", "run", cid, "--json", now="2026-11-03 13:00")
        rr = _json(out)
        r.record("voice: outside the call window nothing is dialled", rr.get("dialled") == 0 and "window" in rr.get("stopped", ""),
                 out[-300:])
        code, out = vp("call.py", "run", cid, "--json")
        rr = _json(out)
        r.record("voice: run dials the approved numbers and logs log/calls.csv and one approval row",
                 code == 0 and rr.get("dialled") == 6 and len(mc.read_csv(root / "log" / "calls.csv")) == 6
                 and any(a.get("ref") == f"campaign:{cid}" for a in mc.read_csv(root / "log" / "approvals.csv")), out[-300:])
        code, out = vp("call.py", "sync", "--json")
        sy = _json(out)
        oc = sy.get("outcomes", {})
        sup = [x["value"] for x in mc.read_csv(root / "wiki" / "suppression.csv") if x.get("type") == "phone"]
        leads = sorted((root / "raw" / "lists").glob("*call-leads-*.csv"))
        r.record("voice: sync records outcomes; machine/IVR for the rep; 9 -> suppression; interested -> raw/lists leads",
                 code == 0 and oc.get("interested") == 1 and oc.get("machine") == 1 and oc.get("stop") == 1
                 and oc.get("no_answer") == 1 and "+6591234569" in sup and len(leads) == 1, json.dumps(sy))
        code, out = vp("eval.py", "--json")
        ev = _json(out)
        evc = {c["key"]: c["status"] for c in (ev.get("checks") if isinstance(ev, dict) else ev) or []}
        r.record("voice: eval call checks pass for approved, in-window, DNC-checked calls",
                 all(evc.get(k) == "PASS" for k in ("call_approval", "call_window", "call_suppressed", "call_dnc",
                                                    "call_india")), json.dumps({k: v for k, v in evc.items() if "call" in k}))
        code, out = vp("call.py", "run", cid, "--json")
        rr = _json(out)
        r.record("voice: a second run the same day dials nobody (no-answer retries wait gap_hours)",
                 rr.get("dialled") == 0, out[-300:])
        mc.write_text(root / "knowledge" / "voice_scripts.yaml", VOICE_SCRIPT.replace("Goodbye.", "Bye.", 1))
        code, out = vp("call.py", "run", cid, "--json")
        r.record("voice: a script changed after the preview is refused", code == 1 and "changed" in out, out[-200:])
        mc.write_text(root / "knowledge" / "voice_scripts.yaml", VOICE_SCRIPT.replace("press 9 or say stop", "hang up"))
        code, out = vp("call.py", "preview", "--script", "t-sg", "--list", str(checked), "--json")
        r.record("voice: a script without the opt-out cannot be called",
                 any("opt-out" in x for x in _json(out).get("script_problems", [])), out[-300:])
    finally:
        for p_, t in orig.items():
            mc.write_text(p_, t)
        for f in ("log/calls.csv", "log/voice/deployment.json"):
            (root / f).unlink(missing_ok=True)
        for f in list((root / "raw" / "dnc").glob("*.csv")) + list((root / "raw" / "lists").glob("*call-leads-*.csv")):
            f.unlink()
        shutil.rmtree(root / "voice" / "build", ignore_errors=True)
        shutil.rmtree(root / "voice" / "data", ignore_errors=True)


def t_help(r: Runner) -> None:
    bad = []
    for s in ("mama_common.py", "session_start.py", "sync.py", "build_index.py",
              "build_books.py", "find.py", "guard.py", "lint.py", "sync_skills.py",
              "ingest.py", "eval.py", "fetch_dataset.py", "resolve.py", "score.py", "recommend.py",
              "draft_check.py", "classify_reply.py", "suppress.py", "claim.py", "allocate.py",
              "weekly.py", "crm_update.py", "channels.py", "connect.py", "send.py", "registry_data.py",
              "company_check.py", "company_analytics.py", "appointments.py", "busy_import.py"):
        code, out, _ = r.py(s, "--help")
        if code != 0 or "usage" not in out.lower():
            bad.append(s)
    r.record("all scripts: --help", not bad, ", ".join(bad))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Self-test the Sales Mama scripts on examples/demo "
                                             "in a temporary copy of the repo.")
    ap.add_argument("--keep", action="store_true", help="keep the temp folder")
    ap.add_argument("-v", "--verbose", action="store_true", help="print output of failing steps")
    args = ap.parse_args(argv)
    mc.setup_stdout()
    if mc.yaml is None:
        print(mc.YAML_MISSING)
        return 1
    src = mc.repo_root()
    tmp = Path(tempfile.mkdtemp(prefix="mama-selftest-"))
    root = tmp / "repo"
    runner = Runner(root, args.verbose)
    try:
        setup(src, root)
        sys.path.insert(0, str(root / "scripts"))
        for test in (t_help, t_no_presentation, t_frontmatter, t_guard, t_lint, t_lint_secrets, t_find, t_index, t_books, t_session,
                     t_sync, t_skills, t_ingest, t_fetch, t_resolve, t_score, t_recommend, t_eval,
                     t_draft_check, t_send, t_company_check, t_company_analytics, t_classify, t_suppress, t_claim, t_claim_race, t_allocate,
                     t_weekly, t_crm_update, t_appointments, t_busy, t_voice):
            try:
                test(runner)
            except Exception as exc:  # noqa: BLE001
                runner.record(f"{test.__name__}: crashed", False, f"{type(exc).__name__}: {exc}")
    except Exception as exc:  # noqa: BLE001
        runner.record("setup", False, f"{type(exc).__name__}: {exc}")
    finally:
        if args.keep:
            print(f"Temp folder kept: {tmp}")
        else:
            _rmtree(tmp)

    width = max(len(n) for n, _, _ in runner.results)
    print(f"{'Check'.ljust(width)}  Result  Detail")
    print(f"{'-' * width}  ------  ------")
    for name, ok, detail in runner.results:
        print(f"{name.ljust(width)}  {'PASS' if ok else 'FAIL':6}  {'' if ok else detail}".rstrip())
    failed = sum(1 for _, ok, _ in runner.results if not ok)
    print(f"\n{len(runner.results) - failed}/{len(runner.results)} passed"
          + (f", {failed} FAILED" if failed else " — all good"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
