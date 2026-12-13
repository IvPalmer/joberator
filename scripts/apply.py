"""Auto-apply CLI: targeted, capped, truthful. See skills/auto-apply/SKILL.md.

    python scripts/apply.py queue                      # eligible + score >= min + checked prep -> queued
    python scripts/apply.py fill 12                    # fill the form, screenshot, stop before submit
    python scripts/apply.py submit 12                  # re-fill the reviewed answers, submit, verify
    python scripts/apply.py run --mode review --limit 5
    python scripts/apply.py run --mode auto --limit 5  # submits only clean forms, under the daily cap
    python scripts/apply.py status 12                  # last attempt: answers, sources, screenshot
    python scripts/apply.py answers list
    python scripts/apply.py answers pending 12
    python scripts/apply.py answers resolve 12 57:abc123... 2   # displayed attempt:question-ref, option 2
    python scripts/apply.py answers set notice_period "2 weeks"
    python scripts/apply.py answers resolve 12 57:abc123... "Python" --remember  # eligible questions only

Settings: "auto_apply" in ~/.joberator/config.json (min_score, daily_cap, resume_path, headless,
browser_executable). Answers: ~/.joberator/answers.json (copy mcp/answers.example.json).
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcp"))
import answers as bank_mod  # noqa: E402
import auto_apply  # noqa: E402


def _print_result(r):
    print(f"#{r['job_id']}: {r['status']} - {r.get('reason', '')}")
    if r.get("url"):
        print(f"  {r.get('ats') or '?'}: {r['url']}")
    for f in r.get("fields", []):
        mark = {"filled": "ok ", "skipped": "-- ", "needs_input": "?? "}[f["outcome"]]
        req = "*" if f["required"] else " "
        print(f"  {mark}{req} {f['question'][:70]} = {f.get('answer') if f.get('answer') is not None else ''}  [{f.get('source')}]")
    if r.get("screenshot"):
        print(f"  screenshot: {r['screenshot']}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default=auto_apply.DB_PATH)
    ap.add_argument("--headed", action="store_true", help="show the browser")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("queue")
    for name in ("fill", "submit", "status"):
        p = sub.add_parser(name)
        p.add_argument("job_id", type=int)
        if name == "fill":
            p.add_argument("--mode", choices=("review", "auto"), default="review")
            p.add_argument("--url", help="use this application URL instead of the job's")
    r = sub.add_parser("run")
    r.add_argument("--mode", choices=("review", "auto"), default="review")
    r.add_argument("--limit", type=int, default=5)
    a = sub.add_parser("answers")
    asub = a.add_subparsers(dest="acmd", required=True)
    asub.add_parser("list")
    pending = asub.add_parser("pending")
    pending.add_argument("job_id", type=int, nargs="?")
    resolve = asub.add_parser("resolve")
    resolve.add_argument("job_id", type=int)
    resolve.add_argument("question_ref", help="attempt-qualified reference printed by answers pending")
    resolve.add_argument("answer", nargs="+")
    resolve.add_argument("--remember", action="store_true", help="reuse an eligible employer-independent answer globally")
    s = asub.add_parser("set")
    s.add_argument("--question", help="store the answer for this exact question")
    s.add_argument("--options", help="the question's offered options, separated by |")
    s.add_argument("key_or_value", nargs="+")
    args = ap.parse_args(argv)

    if args.cmd == "answers":
        if args.acmd in ("pending", "resolve"):
            conn = auto_apply.connect(args.db)
            try:
                if args.acmd == "pending":
                    questions = auto_apply.pending_questions(conn, args.job_id)
                    for question in questions:
                        print(f"Job #{question['job_id']} Attempt #{question['attempt_id']} Question {question['number']} ref {question['ref']}: {question['question']} ({question['field_type']})")
                        print("  Remember: " + ("eligible (--remember)" if question["rememberable"] else "not eligible; application only"))
                        for n, label in enumerate(question["options"] or [], 1):
                            print(f"  {n}. {label}")
                        if not question["cache_key"]:
                            print("  Refill to record the current options and cache key")
                        elif not question["options"]:
                            print("  Free text or configured bank entry required")
                    if not questions:
                        print("No pending questions")
                else:
                    result = auto_apply.resolve_pending_answer(conn, args.job_id, args.question_ref, " ".join(args.answer), remember=args.remember)
                    print(f"Saved {result['ref']} for #{args.job_id}: {result['answer']}; refill to verify")
            except ValueError as error:
                print(str(error), file=sys.stderr)
                return 2
            finally:
                conn.close()
            return 0
        bank = bank_mod.load_bank()
        if args.acmd == "list":
            print(json.dumps(bank, indent=2, ensure_ascii=False))
            return 0
        if args.question:
            try:
                bank_mod.set_answer(bank, " ".join(args.key_or_value), question=args.question,
                                    options=args.options.split("|") if args.options else None)
            except ValueError as error:
                print(str(error), file=sys.stderr)
                return 2
        else:
            if len(args.key_or_value) < 2:
                raise SystemExit("answers set <key> <value>  or  answers set --question <q> <value>")
            key, value = args.key_or_value[0], " ".join(args.key_or_value[1:])
            try:
                value = json.loads(value) if value[:1] in "{[" else value
            except ValueError:
                pass
            bank_mod.set_answer(bank, value, key=key)
        bank_mod.save_bank(bank)
        print(f"Saved to {bank_mod.BANK_PATH}")
        return 0

    conn = auto_apply.connect(args.db)
    settings = auto_apply.load_settings()
    if args.headed:
        settings["headless"] = False
    try:
        if args.cmd == "queue":
            out = auto_apply.queue(conn, settings)
            for j in out["queued"]:
                print(f"queued #{j['id']} {j['title']} at {j['company']} ({j['score']}%)")
            for j in out["skipped"]:
                print(f"skip   #{j['id']} {j['title']} at {j['company']}: {j['reason']}")
            print(f"{len(out['queued'])} queued, {len(out['skipped'])} not ready")
        elif args.cmd == "status":
            last = auto_apply.last_attempt(conn, args.job_id)
            print(json.dumps(last, indent=2, ensure_ascii=False) if last else f"No attempts for #{args.job_id}")
        elif args.cmd == "fill":
            _print_result(auto_apply.fill_job(conn, args.job_id, args.mode, settings, url=args.url))
        elif args.cmd == "submit":
            _print_result(auto_apply.submit_job(conn, args.job_id, settings=settings))
        elif args.cmd == "run":
            results = auto_apply.run(conn, args.mode, args.limit, settings)
            for res in results:
                _print_result(res)
            print(f"{len(results)} job(s); submitted today: {auto_apply.submitted_today(conn)}/{settings['daily_cap']}")
    except auto_apply.PlaywrightMissing as e:
        print(str(e), file=sys.stderr)
        return 2
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
