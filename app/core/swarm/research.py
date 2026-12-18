"""Slighty V0.1.7 — Parallel multi-question deep research runner."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urldefrag

from core import outcome
from core.swarm.model_router import NoModelAvailable
from core.swarm.store import atomic_write_json, safe_read_json

MAX_SUBQ = 8
MAX_GAPS = 3
MAX_CYCLES = 2
MIN_SOURCES = 2
WRITE_SHARE = 0.20
MIN_WRITE_SECONDS = 40

FINDING_DECL = {
    "name": "record_finding",
    "description": (
        "Record one verified finding. claim = concise fact; source_url = full page URL; "
        "quote = exact passage copied from that page; stance = supports | contradicts | context."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "claim": {"type": "STRING"},
            "source_url": {"type": "STRING"},
            "source_title": {"type": "STRING"},
            "quote": {"type": "STRING"},
            "stance": {"type": "STRING", "enum": ["supports", "contradicts", "context"]},
            "date": {"type": "STRING"},
        },
        "required": ["claim", "source_url", "quote"],
    },
}

DONE_DECL = {
    "name": "subquestion_done",
    "description": "Finish the current sub-question with a 1-2 sentence summary and confidence.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "summary": {"type": "STRING"},
            "confidence": {"type": "STRING", "enum": ["low", "medium", "high"]},
        },
        "required": ["summary"],
    },
}

_CHECK_LABEL = {
    "exact": "quote verified",
    "partial": "quote partly verified",
    "missing": "QUOTE NOT FOUND ON PAGE — unverified",
    "unread": "page unread — unverified",
    "no-quote": "no quote — unverified",
}


class _AbortResearch(Exception):
    pass


def _norm(text: str) -> str:
    txt = unicodedata.normalize("NFKC", str(text or "")).casefold().replace(chr(0x307), "")
    return " ".join(re.findall(r"\w+", txt))


def quote_support(quote: str, page: str) -> str:
    q, p = _norm(quote), _norm(page)
    if not q or not p:
        return "missing"
    if q in p:
        return "exact"
    words = q.split()
    if len(words) < 8:
        return "missing"
    windows = [" ".join(words[i:i + 6]) for i in range(0, len(words) - 5, 3)]
    hits = sum(1 for w in windows if w in p) / max(1, len(windows))
    return "partial" if hits >= 0.6 else "missing"


def parse_json_obj(text: str):
    from core.gemini import parse_json as _parse
    val = _parse(str(text or ""))
    return val if isinstance(val, dict) else None


def fix_citations(body: str, valid: set[int]) -> str:
    def _one(m):
        nums = [x.strip() for x in m.group(1).split(",")]
        return "[" + ", ".join(x if int(x) in valid else "?" for x in nums) + "]"
    return re.sub(r"\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\]", _one, body)


def _plain(text: str, limit: int) -> str:
    txt = " ".join(re.sub(r"[#*_`>|]+", " ", str(text or "")).split())
    return txt if len(txt) <= limit else txt[:limit - 1].rstrip() + "…"


def _url_key(url: str) -> str:
    u = urldefrag(str(url or "").strip())[0]
    return u[:-1] if u.endswith("/") else u


class ParallelResearchRunner:
    """Executes research sub-questions concurrently and verifies quotes."""

    def __init__(self, engine, tid: str, flags: dict, ask, tools, profile):
        self.e = engine
        self.tid = tid
        self.flags = flags
        self.ask = ask
        self.tools = tools
        self.profile = profile
        self.store = engine.store
        self.wd = self.store.workdir(tid)
        (self.wd / "pages").mkdir(parents=True, exist_ok=True)
        self._io_lock = threading.RLock()
        tools.on_page = self._on_page
        task = self.store.get(tid)
        self.used_s = float(task["used"]["seconds"])
        self.rounds = int(task["used"]["rounds"])
        self._auto_tried: set[str] = set()

    def _task(self) -> dict:
        return self.store.get(self.tid)

    def _state(self) -> dict:
        return dict(self._task().get("research") or {})

    def _set_state(self, **fields) -> None:
        self.store.mutate(self.tid, lambda t: t.setdefault("research", {}).update(fields))

    def _budget_s(self) -> float:
        return self._task()["budget"]["minutes"] * 60.0

    def _left(self) -> float:
        return self._budget_s() - self.used_s

    def _reserve(self) -> float:
        return max(MIN_WRITE_SECONDS, self._budget_s() * WRITE_SHARE)

    def _spend(self, seconds: float, rounds: int = 0) -> None:
        with self._io_lock:
            self.used_s += max(0.0, seconds)
            self.rounds += rounds
            self.e._account(self.tid, self.used_s, self.rounds)

    def _check(self) -> None:
        if self.flags["halt"]:
            raise _AbortResearch()
        if self.flags["cancel"]:
            self.e._finish(self.tid, "cancelled")
            raise _AbortResearch()

    def _wrap(self) -> bool:
        return bool(self.flags["finish"] or self._task().get("wrap_up"))

    def _progress(self, text: str) -> None:
        self.e._event(self.tid, "progress", text)
        self.e._notify("progress", self.tid, text)

    def _system(self, phase: str, body: str) -> str:
        base = self.e._system_prompt(self._task(), self.profile, True)
        return f"{base}\n\n[PHASE: {phase}]\n{body.strip()}"

    def _call(self, system: str, turns: list, decls) -> dict:
        from core.swarm.engine import trim_turns, QUOTA_WAIT
        began = self.e._clock()
        try:
            return self.ask(system, trim_turns(turns), decls)
        except NoModelAvailable as err:
            self._spend(self.e._clock() - began)
            if err.transient:
                self.store.update(self.tid, status="waiting_quota", quota_until=self.e._clock() + QUOTA_WAIT)
                self.e._event(self.tid, "state", f"waiting for model: {str(err)[:140]}")
                self.e._notify("waiting", self.tid, str(err))
            else:
                self.e._finish(self.tid, "failed", error=str(err))
            raise _AbortResearch() from None

    def _soft_call(self, system: str, turns: list) -> dict | None:
        from core.swarm.engine import trim_turns
        began = self.e._clock()
        try:
            return self.ask(system, trim_turns(turns), None)
        except NoModelAvailable:
            return None
        finally:
            self._spend(self.e._clock() - began)

    def _sources(self) -> dict:
        with self._io_lock:
            data = safe_read_json(self.wd / "sources.json", {})
            return data if isinstance(data, dict) else {}

    def _save_sources(self, data: dict) -> None:
        with self._io_lock:
            atomic_write_json(self.wd / "sources.json", data)

    def _next_n(self, data: dict) -> int:
        return 1 + max([s["n"] for s in data.values() if s.get("n")] or [0])

    def _source(self, url: str, title: str = "") -> dict:
        with self._io_lock:
            data = self._sources()
            key = _url_key(url)
            entry = data.get(key)
            if entry is None:
                entry = {"n": self._next_n(data), "url": url, "title": "", "read": False, "page": ""}
            if title and not entry.get("title"):
                entry["title"] = str(title)[:200]
            data[key] = entry
            self._save_sources(data)
            return entry

    def _on_page(self, requested: str, doc: dict) -> None:
        name = hashlib.sha1(_url_key(doc["url"]).encode("utf-8")).hexdigest()[:16] + ".txt"
        (self.wd / "pages" / name).write_text(doc["text"], encoding="utf-8")
        with self._io_lock:
            data = self._sources()
            keys = {_url_key(requested), _url_key(doc["url"])}
            known = [data[k] for k in keys if k in data]
            entry = dict(known[0]) if known else {
                "n": self._next_n(data), "url": doc["url"], "title": "", "read": False, "page": ""
            }
            entry.update(read=True, page=name, title=entry.get("title") or doc.get("title") or "")
            for k in keys:
                data[k] = entry
            self._save_sources(data)

    def _page_text(self, url: str) -> str:
        entry = self._sources().get(_url_key(url))
        if not entry or not entry.get("page"):
            return ""
        try:
            return (self.wd / "pages" / entry["page"]).read_text(encoding="utf-8")
        except OSError:
            return ""

    def _findings(self) -> list[dict]:
        with self._io_lock:
            path = self.wd / "findings.jsonl"
            if not path.exists():
                return []
            out = []
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
            return out

    def _record(self, sid: int, args: dict) -> str:
        claim = " ".join(str(args.get("claim") or "").split())[:700]
        url = str(args.get("source_url") or "").strip()
        if not claim or not url.startswith(("http://", "https://")):
            return outcome.failed("record_finding", "needs claim and http(s) source_url")
        page = self._page_text(url)
        with self._io_lock:
            should_fetch = (
                not page and "fetch_page" in self.tools.names and _url_key(url) not in self._auto_tried
            )
            if should_fetch:
                self._auto_tried.add(_url_key(url))
        if should_fetch:
            self.e._event(self.tid, "tool", f"fetch_page {url[:100]}")
            self.tools.execute("fetch_page", {"url": url})
            page = self._page_text(url)
        src = self._source(url, title=args.get("source_title") or "")
        quote = " ".join(str(args.get("quote") or "").split())[:500]
        if not page:
            support = "unread"
        elif not quote:
            support = "no-quote"
        else:
            support = quote_support(quote, page)
        rec = {
            "n": src["n"],
            "subq": sid,
            "claim": claim,
            "quote": quote,
            "support": support,
            "stance": str(args.get("stance") or "supports")[:12],
            "date": str(args.get("date") or "")[:40],
        }
        with self._io_lock:
            with (self.wd / "findings.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.e._event(self.tid, "finding", f"[{src['n']}] {claim}")
        return outcome.done("record_finding", source=src["n"], quote_check=support)

    def run(self) -> None:
        now = self.e._clock()
        task = self._task()
        self.store.mutate(self.tid, lambda t: t.update(status="running", started=t.get("started") or now))
        if not task.get("started"):
            self.e._notify("started", self.tid, "")
        self.e._event(self.tid, "state", "running")
        try:
            while True:
                self._check()
                phase = self._state().get("phase") or "plan"
                if self._wrap() and phase in ("plan", "investigate", "review"):
                    self._set_state(phase="write")
                    continue
                if phase == "plan":
                    self._plan()
                elif phase == "investigate":
                    self._investigate_parallel()
                elif phase == "review":
                    self._review()
                else:
                    self._write()
                    return
        except _AbortResearch:
            return

    def _plan(self) -> None:
        task = self._task()
        minutes = task["budget"]["minutes"]
        n = 3 if minutes <= 4 else 4 if minutes <= 12 else MAX_SUBQ
        system = self._system(
            "PLAN",
            f"Split the research task into {n} independent sub-questions that can be investigated IN PARALLEL. "
            'Return ONLY JSON: {"goal":"...","report_language":"...","complete_answer":"...",'
            '"subquestions":[{"q":"...","queries":["...","..."]}]}',
        )
        began = self.e._clock()
        reply = self._call(system, [{"role": "user", "text": f"[TASK]\n{task['task']}"}], None)
        self._spend(self.e._clock() - began, 1)
        data = parse_json_obj(reply.get("text")) or {}
        subqs = [
            s for s in (data.get("subquestions") or [])
            if isinstance(s, dict) and str(s.get("q") or "").strip()
        ]
        if not subqs:
            subqs = [{"q": task["task"], "queries": []}]
        plan = {
            "goal": str(data.get("goal") or task["task"])[:600],
            "language": str(data.get("report_language") or "")[:40],
            "complete": str(data.get("complete_answer") or "")[:800],
            "subqs": [
                {
                    "id": i + 1,
                    "q": _plain(s["q"], 300),
                    "queries": [str(x)[:200] for x in (s.get("queries") or [])][:4],
                    "status": "pending",
                    "rounds": 0,
                    "summary": "",
                    "confidence": "",
                    "nudged": False,
                }
                for i, s in enumerate(subqs[:n])
            ],
        }
        atomic_write_json(self.wd / "plan.json", plan)
        self._set_state(phase="investigate", plan=plan, cycle=0)
        self._progress(f"Parallel plan ({len(plan['subqs'])} sub-questions): " + " | ".join(s["q"] for s in plan["subqs"]))

    def _mark(self, sid: int, **fields) -> None:
        if "summary" in fields:
            fields["summary"] = _plain(fields["summary"], 400)

        def fn(t):
            for s in t["research"]["plan"]["subqs"]:
                if s["id"] == sid:
                    s.update(fields)

        self.store.mutate(self.tid, fn)

    def _subq(self, sid: int) -> dict:
        return next(s for s in self._state()["plan"]["subqs"] if s["id"] == sid)

    def _investigate_parallel(self) -> None:
        pending = [sq for sq in self._state()["plan"]["subqs"] if sq["status"] != "done"]
        if pending and not self._wrap() and self._left() > self._reserve():
            workers = min(4, len(pending))
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix=f"res-{self.tid}") as pool:
                futs = {pool.submit(self._subquestion, sq["id"]): sq["id"] for sq in pending}
                for fut in as_completed(futs):
                    try:
                        fut.result()
                    except _AbortResearch:
                        raise
                    except Exception as exc:
                        sid = futs[fut]
                        self._mark(sid, status="done", confidence="low", summary=f"error: {exc}")

        for s in self._state()["plan"]["subqs"]:
            if s["status"] != "done":
                self._mark(
                    s["id"],
                    status="done",
                    confidence=s.get("confidence") or "low",
                    summary=s.get("summary") or "closed at budget limit",
                )
        self._set_state(phase="write" if (self._wrap() or self._left() <= self._reserve()) else "review")

    def _subquestion(self, sid: int) -> None:
        plan = self._state()["plan"]
        sq = next(s for s in plan["subqs"] if s["id"] == sid)
        allot_r = max(4, min(18, (self._task()["budget"]["rounds"] // max(1, len(plan["subqs"])))))
        key = f"sq{sid}"
        turns = self.store.load_turns(self.tid, key)
        if not turns:
            turns = [{
                "role": "user",
                "text": (
                    f"[GOAL] {plan['goal']}\n[SUB-QUESTION {sid}] {sq['q']}\n"
                    f"Suggested queries: {'; '.join(sq['queries']) or 'choose your own'}\n"
                    f"Use parallel_search and parallel_fetch to gather evidence fast."
                ),
            }]
            self.store.save_turns(self.tid, turns, key)

        self.e._event(self.tid, "progress", f"Q{sid}: {sq['q']}")
        system = self._system(
            "INVESTIGATE",
            f"Investigate sub-question {sid}. Use parallel_search with multiple queries, then parallel_fetch "
            "on top pages. Record facts with record_finding (exact quotes). Call subquestion_done once "
            f"at least {MIN_SOURCES} independent sources are recorded.",
        )
        decls = self.tools.declarations() + [FINDING_DECL, DONE_DECL]
        seen: dict[str, str] = {}
        rounds_here = 0

        while True:
            self._check()
            wrap = self._wrap() or self._left() <= self._reserve() or rounds_here >= allot_r
            now_decls = [FINDING_DECL, DONE_DECL] if wrap else decls
            if wrap:
                turns.append({"role": "user", "text": "[WRAP UP] Record remaining findings and call subquestion_done now."})

            began = self.e._clock()
            reply = self._call(system, turns, now_decls)
            turns.append({"role": "model", "text": reply.get("text") or "", "calls": reply.get("calls") or []})
            calls = reply.get("calls") or []
            if not calls:
                self._mark(sid, status="done", summary=reply.get("text") or "", confidence="medium")
                self.store.save_turns(self.tid, turns, key)
                self._spend(self.e._clock() - began, 1)
                return

            # Execute tool calls inside this sub-question in parallel!
            results = []
            closed = False

            def _exec_one(call):
                cname, cargs = call["name"], call.get("args") or {}
                if cname == "record_finding":
                    return call, self._record(sid, cargs), False
                if cname == "subquestion_done":
                    self._mark(
                        sid,
                        status="done",
                        summary=str(cargs.get("summary") or ""),
                        confidence=str(cargs.get("confidence") or "medium")[:8],
                    )
                    return call, outcome.done("subquestion_done", question=sid), True
                sig = cname + json.dumps(cargs, sort_keys=True, ensure_ascii=False)
                with self._io_lock:
                    cached = seen.get(sig)
                if cached is None:
                    self.e._event(self.tid, "tool", f"Q{sid}:{cname}")
                    val = self.tools.execute(cname, cargs)
                    with self._io_lock:
                        seen[sig] = val
                    return call, val, False
                return call, cached, False

            with ThreadPoolExecutor(max_workers=min(6, len(calls)), thread_name_prefix=f"q{sid}-tools") as tpool:
                futs = [tpool.submit(_exec_one, c) for c in calls]
                for fut in futs:
                    c, res, did_close = fut.result()
                    results.append({"id": c["id"], "name": c["name"], "result": res})
                    if did_close:
                        closed = True

            turns.append({"role": "tool", "results": results})
            self.store.save_turns(self.tid, turns, key)
            rounds_here += 1
            self._mark(sid, rounds=rounds_here)
            self._spend(self.e._clock() - began, 1)
            if closed or wrap:
                return

    def _digest(self, findings: list[dict], renumber: dict | None = None, limit: int = 55_000) -> str:
        plan = self._state()["plan"]
        lines = []
        for sq in plan["subqs"]:
            lines.append(f"\n## Q{sq['id']}: {sq['q']}")
            for f in (x for x in findings if x["subq"] == sq["id"]):
                n = renumber.get(f["n"], f["n"]) if renumber else f["n"]
                q = f' — "{f["quote"]}"' if f["quote"] else ""
                lines.append(f"[{n}] {f['claim']}{q} · {_CHECK_LABEL.get(f['support'], f['support'])}")
        txt = "\n".join(lines).strip()
        return txt if len(txt) <= limit else txt[:limit] + "\n[truncated]"

    def _review(self) -> None:
        state = self._state()
        cycle = int(state.get("cycle") or 0)
        if cycle >= MAX_CYCLES or self._left() <= self._reserve() * 1.5:
            self._set_state(phase="write")
            return
        plan = state["plan"]
        system = self._system(
            "REVIEW",
            f'Identify up to {MAX_GAPS} critical gaps in the findings. Return JSON: {{"gaps":[{{"q":"...","queries":["..."]}}]}}',
        )
        began = self.e._clock()
        reply = self._call(
            system,
            [{"role": "user", "text": f"[GOAL] {plan['goal']}\n\n[FINDINGS]\n{self._digest(self._findings())}"}],
            None,
        )
        self._spend(self.e._clock() - began, 1)
        gaps = [
            g for g in ((parse_json_obj(reply.get("text")) or {}).get("gaps") or [])
            if isinstance(g, dict) and str(g.get("q") or "").strip()
        ][:MAX_GAPS]
        if not gaps:
            self._set_state(phase="write", cycle=cycle + 1)
            return
        next_id = 1 + max(s["id"] for s in plan["subqs"])
        new_sqs = [
            {
                "id": next_id + i,
                "q": _plain(g["q"], 300),
                "queries": [str(x)[:200] for x in (g.get("queries") or [])][:4],
                "status": "pending",
                "rounds": 0,
                "summary": "",
                "confidence": "",
                "nudged": False,
            }
            for i, g in enumerate(gaps)
        ]
        self.store.mutate(
            self.tid,
            lambda t: (
                t["research"]["plan"]["subqs"].extend(new_sqs),
                t["research"].update(phase="investigate", cycle=cycle + 1),
            ),
        )

    def _write(self) -> None:
        task, state = self._task(), self._state()
        plan = state.get("plan") or {"goal": task["task"], "language": "", "subqs": []}
        findings = self._findings()
        by_n = {e["n"]: e for e in self._sources().values() if e.get("n")}
        used = []
        for f in findings:
            if f["n"] not in used and f["n"] in by_n:
                used.append(f["n"])
        renumber = {old: i + 1 for i, old in enumerate(used)}
        valid = set(renumber.values())
        lang = plan.get("language") or "the task language"

        system = self._system(
            "WRITE",
            f"Write the final structured Markdown report in {lang} using ONLY the findings below. "
            "Lead with a crisp executive answer, then detailed comparison/breakdown with [n] citations.",
        )
        began = self.e._clock()
        reply = self._call(
            system,
            [{
                "role": "user",
                "text": f"[TASK]\n{task['task']}\n\n[FINDINGS]\n{self._digest(findings, renumber) or '(none)'}",
            }],
            None,
        )
        self._spend(self.e._clock() - began, 1)
        body = fix_citations((reply.get("text") or "").strip() or "No findings recorded.", valid)
        src_lines = [
            f"{renumber[n]}. {by_n[n].get('title') or by_n[n]['url']} — {by_n[n]['url']}"
            for n in used
        ]
        result = "\n".join([body, "", "## Sources", "", "\n".join(src_lines) or "_None recorded._"])
        self._set_state(phase="done")
        self.e._complete(self.tid, result)
