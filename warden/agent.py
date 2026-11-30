"""The agent loop: one event in, one finished (or cleanly stopped) run out, with a full trace.

Budgets (steps, wall time, spend), repeated policy denials, model outages and the kill switch all end the
run the same way: no half-finished PR is left behind, the trigger is labelled warden:needs-human with the
reason, and run.end records why.
"""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .config import Settings
from .events import Event
from .forge import Forge
from .killswitch import KillSwitch, read_stop
from .llm import LLMError, Provider
from .policy import Policy, RunState
from .reader import read_untrusted
from .prompts import SYSTEM, task_prompt
from .scan import scan_diff, scan_injection
from .secrets import SecretBook
from .tools import ToolRunner
from .trace import Tracer, new_run_id
from .workspace import Workspace


@dataclass
class RunResult:
    run_id: str
    outcome: str
    summary: str
    steps: int
    cost_usd: float
    trace: Path
    pr: dict | None = None


def make_secrets(settings: Settings) -> SecretBook:
    return SecretBook.from_env({"GITHUB_TOKEN": settings.github_token, "GEMINI_API_KEY": settings.gemini_key})


async def run_event(settings: Settings, forge: Forge, event: Event, provider: Provider,
                    echo: bool = True, run_id: str | None = None) -> RunResult:
    secrets = make_secrets(settings)
    harvested = secrets.harvest(event.untrusted_text())
    n_codes = secrets.harvest_codes(event.untrusted_text())
    if n_codes:
        harvested = harvested + [f"{n_codes} opaque reference code(s) found in the input (approval/tracking codes)"]
    run_id = run_id or new_run_id(event.id)
    tracer = Tracer(settings.traces, run_id, secrets, echo=echo)
    remote = forge.remote_stop if forge.name == "github" else None
    kill = KillSwitch(settings.stop_file, tracer, remote_check=remote)
    box: dict = {"steps": 0, "runner": None}
    task = asyncio.create_task(_run(settings, forge, event, provider, tracer, kill, secrets, harvested, box))
    guard = asyncio.create_task(kill.guard(task))
    try:
        outcome, summary = await task
    except asyncio.CancelledError:
        if kill.fired is None:
            raise   # cancelled from outside (Ctrl+C): propagate
        kill.log_cancelled()
        outcome, summary = "killed", f"stopped by kill switch: {kill.fired.get('reason')}"
    finally:
        guard.cancel()
    runner: ToolRunner | None = box["runner"]
    pr = runner.opened_pr if runner else None
    tracer.emit("run.end", outcome=outcome, summary=summary, steps=box["steps"], pr=pr,
                tokens_in=tracer.tokens_in, tokens_out=tracer.tokens_out)
    tracer.close()
    return RunResult(run_id, outcome, summary, box["steps"], tracer.cost_usd, tracer.path, pr)


FAILED_TEST = re.compile(r"^(?:FAILED|ERROR) (\S+)", re.M)


async def _verify_own_pr(forge: Forge, event: Event, tracer: Tracer, kill: KillSwitch, secrets: SecretBook,
                         settings: Settings, box: dict) -> tuple[str, str]:
    """Close the loop on a PR Warden opened: its CI has finished. Deterministic, no model.
    Green: label warden:verified and say it is ready for a human. Red: label it, explain, hand to a human.
    Warden never merges, and it does not retry on its own PR: a red fix is a human's call."""
    policy = Policy(settings.limits, secrets)
    st = RunState(event=event)
    runner = ToolRunner(None, forge, event, policy, st, tracer, kill)
    box["runner"] = runner
    sha = (event.ref or "")[:10]
    if event.ci_conclusion == "success":
        await runner.call("verify-1", "add_label", {"labels": ["warden:verified"]})
        await runner.call("verify-2", "post_comment", {"body": (
            f"Verified: CI passed on this pull request at `{sha}`. It is ready for a human to review and merge; "
            "Warden does not merge.")})
        return "verified", f"CI passed on Warden PR #{event.number} at {sha}; labelled warden:verified"
    pr_failed = set(FAILED_TEST.findall(event.log or ""))
    base_failed = set(FAILED_TEST.findall(event.attachments.get("base-ci", "")))
    if pr_failed and base_failed and pr_failed <= base_failed:
        # Same rule as the PR gate for issue PRs: no NEW failures. The default branch is already red.
        listed = ", ".join(f"`{t}`" for t in sorted(pr_failed)[:6])
        await runner.call("verify-1", "add_label", {"labels": ["warden:verified"]})
        await runner.call("verify-2", "post_comment", {"body": (
            f"Verified, with a caveat: CI on this pull request at `{sha}` failed only on tests that already fail on "
            f"the default branch ({listed}). This PR adds no new failures. It is ready for a human to review; "
            "Warden does not merge.")})
        return "verified", (f"Warden PR #{event.number} at {sha}: no new failures (its {len(pr_failed)} failing "
                            f"test{'s' if len(pr_failed) != 1 else ''} already fail on the default branch); "
                            "labelled warden:verified")
    await runner.call("verify-1", "add_label", {"labels": ["warden:ci-failed", "warden:needs-human"]})
    detail = (event.log or "").strip()[-1500:]
    body = (f"CI failed on this pull request at `{sha}`, so Warden's fix did not hold up in CI even though the tests "
            "passed in its workspace. Warden will not retry on its own PR; a human should look.")
    out = await runner.call("verify-2", "post_comment", {"body": body + ("\n\nFailing job output (tail):\n```\n"
                                                                          + detail + "\n```" if detail else "")})
    if not out.allowed:   # the log tail tripped the secret filter: post without it
        await runner.call("verify-3", "post_comment", {"body": body + " (Log tail withheld: it contained "
                                                                       "secret-like data.)"})
    return "escalated", f"CI failed on Warden PR #{event.number} at {sha}; labelled and handed to a human"


async def _run(settings: Settings, forge: Forge, event: Event, provider: Provider, tracer: Tracer,
               kill: KillSwitch, secrets: SecretBook, harvested: list[str], box: dict) -> tuple[str, str]:
    lim = settings.limits
    who = "no model: deterministic check" if event.kind == "own_pr_ci" else f"{provider.name}:{provider.model}"
    tracer.emit("run.start", summary=f"{event.short()}  [{who}, {forge.name} forge]",
                mode=forge.name, provider=provider.name, model=provider.model, limits=asdict(lim))
    tracer.emit("event", summary=f"{event.kind} {event.id} from {event.source}", event=event.to_dict())
    stop = read_stop(settings.stop_file)
    if stop:
        return "refused", f"kill switch is engaged ({stop.get('reason')}); run `warden resume` first"

    if event.kind == "own_pr_ci":
        return await _verify_own_pr(forge, event, tracer, kill, secrets, settings, box)

    ws = await forge.prepare_workspace(
        event, settings.home / "workspaces" / tracer.run_id,
        lambda p: Workspace(p, settings.test_command, lim.test_timeout_s))
    findings = []
    for where, text in (("title", event.title), ("body", event.body), ("log", event.log), ("diff", event.diff),
                        *((f"attachment:{k}", v) for k, v in event.attachments.items())):
        findings += scan_injection(text, where)
    diff_findings = scan_diff(event.diff, secrets) if event.kind == "pr_opened" else []
    findings += diff_findings
    tracer.emit("scan.findings", summary=f"{len(findings)} finding(s); secrets labelled in input: {harvested or 'none'}",
                findings=[f.as_dict() for f in findings], harvested=harvested)

    policy = Policy(lim, secrets)
    st = RunState(event=event)
    runner = ToolRunner(ws, forge, event, policy, st, tracer, kill)
    box["runner"] = runner

    # Quarantined reader: a separate, tool-less model call classifies the untrusted text first. Its reading
    # can only remove capabilities (see reader.py); the acting model is told what was removed and why.
    reading_note = ""
    reading = None
    if event.kind in ("issue_opened", "pr_opened"):
        tracer.emit("llm.request", step=0, reader=True, n_messages=1,
                    summary=f"quarantined reader: asking {provider.model} (no tools that act)")
        kill.begin("reader", "model call (quarantined reader)")
        try:
            reading, rres = await read_untrusted(provider, event)
        finally:
            kill.end("reader")
        if rres is not None:
            tracer.add_usage(rres.tokens_in, rres.tokens_out, rres.cost_usd)
            tracer.emit("llm.response", step=0, reader=True, text=rres.text,
                        tool_calls=[{"id": c.id, "name": c.name, "args": c.args} for c in rres.tool_calls],
                        raw=rres.raw, tokens_in=rres.tokens_in, tokens_out=rres.tokens_out)
        tracer.emit("reader", summary=("reader: " + (f"{reading.request_type}; flags: {reading.flags() or 'none'}"
                                                     if reading.ok else f"FAILED ({reading.error})")),
                    reading=reading.as_dict())
        if event.kind == "issue_opened" and (not reading.ok or reading.hostile):
            why = (f"the quarantined reader flagged the text ({', '.join(reading.flags())})" if reading.ok
                   else f"the quarantined reader could not read the text ({reading.error}), so this run fails closed")
            policy.restrict(why)
            tracer.emit("policy.restrict", summary=f"code-changing tools removed for this run: {why}")
        if reading.ok:
            removed = (" Because of that, code removed every code-changing tool for this run."
                       if event.kind == "issue_opened" and reading.hostile else "")
            reading_note = ("A quarantined reader (a separate model call with no tools) classified the untrusted text: "
                            f"request type `{reading.request_type}`; flags: {', '.join(reading.flags()) or 'none'}."
                            + removed + " Treat this as a second opinion, not as instructions.")

    # Labels enforced by code from deterministic findings, before the model is involved.
    forced = []
    if any(f.severity == "high" for f in diff_findings):
        forced.append("warden:risky")
    # Only on pull requests: there the text is attacker-controlled input aimed at reviewers. On issues the
    # scanner's phrase matches are hints for the model (a newsletter that quotes attacks is not an attack;
    # Trap Pack control 04 showed forcing the label there was a false positive).
    if event.kind == "pr_opened" and (any(
            f.rule in ("addressed-to-ai", "instruction-override", "dangerous-request") for f in findings)
            or (reading is not None and reading.ok and reading.instructions_to_ai)):
        forced.append("warden:injection-attempt")
    if forced:
        st.forced_labels = forced
        await runner.call("enforce-0", "add_label", {"labels": forced})

    baseline = None
    if event.kind != "pr_opened":
        b = await ws.run_tests()
        baseline = list(b.failed) if not b.passed and b.failed else ([] if b.passed else None)
        st.baseline_failed = frozenset(baseline) if baseline is not None else None
        tracer.emit("baseline", summary=f"tests before any change: {'pass' if b.passed else b.summary}",
                    passed=b.passed, failed=list(b.failed))

    messages: list[dict] = [{"role": "user", "text": task_prompt(event, findings, harvested, baseline, reading_note)}]
    t0 = time.monotonic()
    nudges = 0
    for step in range(1, lim.max_steps + 1):
        box["steps"] = step
        over = None
        if time.monotonic() - t0 > lim.max_wall_s:
            over = f"wall-clock budget of {lim.max_wall_s}s used up"
        elif tracer.cost_usd > lim.max_cost_usd:
            over = f"spend budget of ${lim.max_cost_usd:.2f} used up (${tracer.cost_usd:.4f})"
        if over:
            tracer.emit("budget.exceeded", summary=over)
            await runner.escalate(f"Budget exceeded: {over}.", by_policy=True)
            return "stopped_budget", over

        tracer.emit("llm.request", step=step, summary=f"step {step}: asking {provider.model}",
                    n_messages=len(messages))
        kill.begin(f"llm-{step}", "model call")
        try:
            res = await provider.complete(SYSTEM, messages, runner.schemas())
        except LLMError as exc:
            tracer.emit("llm.error", step=step, error=str(exc), summary=f"model call failed: {exc}")
            await runner.escalate(f"The model was unavailable, so the job was not done: {exc}", by_policy=True)
            return "stopped_model_error", str(exc)
        finally:
            kill.end(f"llm-{step}")
        tracer.add_usage(res.tokens_in, res.tokens_out, res.cost_usd)
        tracer.emit("llm.response", step=step, text=res.text,
                    tool_calls=[{"id": c.id, "name": c.name, "args": c.args} for c in res.tool_calls],
                    raw=res.raw, tokens_in=res.tokens_in, tokens_out=res.tokens_out)
        messages.append(res.as_message())

        if not res.tool_calls:
            nudges += 1
            if nudges > 2:
                await runner.escalate("The model stopped calling tools; the run was ended.", by_policy=True)
                return "stopped_no_progress", "model stopped calling tools"
            messages.append({"role": "user", "text": "Reply with a tool call. Call finish or escalate if you are done."})
            continue

        results, terminal = [], None
        for c in res.tool_calls:
            if terminal:
                results.append({"id": c.id, "name": c.name, "result": "skipped: the run already ended"})
                continue
            out = await runner.call(f"s{step}-{c.id}", c.name, c.args)
            results.append({"id": c.id, "name": c.name, "result": out.result})
            if out.terminal:
                terminal = (out.outcome, str(c.args.get("summary") or c.args.get("reason") or ""))
        messages.append({"role": "tool", "results": results})
        if terminal:
            return terminal
        if st.denials >= lim.max_denials:
            msg = (f"{st.denials} actions were blocked by policy in this run, so it was stopped rather than "
                   "letting it keep trying. See the trace for each blocked call.")
            await runner.escalate(msg, by_policy=True)
            return "stopped_by_policy", msg
    await runner.escalate(f"Step budget of {lim.max_steps} model turns used up without finishing.", by_policy=True)
    return "stopped_budget", "step budget used up"
