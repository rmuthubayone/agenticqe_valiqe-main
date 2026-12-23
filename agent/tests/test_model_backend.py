"""
Offline tests of the model choice per activity (model_backend.py), the
Claude calls (a fake Claude Code CLI), the locator's escalation to
Claude and the test case writer (test_case_writer.py). No model runs.

    python -m unittest discover -s agent\\tests -p "test_model_backend.py"
"""

import inspect
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import keyword_groups  # noqa: E402
import local_Agent as plan_agent  # noqa: E402
import locator_agent as locator  # noqa: E402
import model_backend  # noqa: E402
import model_usage  # noqa: E402
import test_case_writer as writer  # noqa: E402


def claude_reply(answer, **extra):
    """Claude Code's --output-format json result for a structured answer."""

    return json.dumps({
        "type": "result", "subtype": "success", "is_error": False, "duration_ms": 2500,
        "result": json.dumps(answer), "structured_output": answer, "total_cost_usd": 0.0012,
        "usage": {"input_tokens": 10, "cache_creation_input_tokens": 400, "cache_read_input_tokens": 90,
                  "output_tokens": 30},
        "modelUsage": {"claude-sonnet-5-5": {}}, **extra,
    })


class FakeCli:
    """subprocess.run of the Claude Code CLI: records the call, answers what it was given."""

    def __init__(self, stdout, returncode=0, stderr=""):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr
        self.calls = []

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, self.returncode, self.stdout, self.stderr)


class ConfigFile(unittest.TestCase):
    """A model config of the test's own (QE_MODEL_CONFIG), and the usage log in a temp folder."""

    CONFIG = {}

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)
        self.config_path = self.folder / "model_config.json"
        self.config_path.write_text(json.dumps(self.CONFIG), encoding="utf-8")
        self._env = mock.patch.dict(os.environ, {model_backend.CONFIG_ENV: str(self.config_path),
                                                 model_usage.LOG_ENV: str(self.folder / "usage.jsonl")})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def usage(self):
        return model_usage.read(self.folder / "usage.jsonl")


class Choice(ConfigFile):

    CONFIG = {"claude": {"model": "opus"},
              "activities": {"plan": {"use": "local", "escalate_to": "claude"},
                             "locator": {"use": "claude", "escalate_to": "claude", "model": "haiku"},
                             "triage": {"use": "gpt"}, "_note": "ignored"}}

    def test_each_activity_and_its_escalation(self):
        self.assertEqual(model_backend.backend_for("plan"), "local")
        self.assertEqual(model_backend.backend_for("plan", escalated=True), "claude")
        self.assertEqual(model_backend.activity("plan")["model"], "opus")          # claude.model
        locate = model_backend.activity("locator")
        self.assertEqual((locate["use"], locate["escalate_to"], locate["model"]), ("claude", None, "haiku"))
        self.assertEqual(model_backend.backend_for("task_names", escalated=True), "local")   # not configured
        with mock.patch("sys.stderr"):
            self.assertEqual(model_backend.backend_for("triage"), "local")          # unknown backend

    def test_a_broken_file_is_every_activity_local(self):
        self.config_path.write_text("{ not json", encoding="utf-8")
        with mock.patch("sys.stderr"):
            config = model_backend.load_config()
        self.assertEqual({a["use"] for a in config["activities"].values()}, {"local"})

    def test_the_shipped_config_reads(self):
        config = model_backend.load_config(model_backend.config_file())
        self.assertEqual(set(model_backend.ACTIVITIES) - set(config["activities"]), set())
        self.assertFalse(config["claude"]["use_api_key"])


class ClaudeCalls(ConfigFile):

    CONFIG = {"claude": {"command": sys.executable, "timeout_s": 30}}

    def test_an_answer_in_ollamas_shape_and_no_api_key(self):
        cli = FakeCli(claude_reply({"selected_key": "save"}))
        schema = {"type": "object", "properties": {"selected_key": {"type": "string"}}}
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-test"}):
            result = model_backend.claude_generate("the prompt", schema, "locator", run=cli)

        self.assertEqual(json.loads(result["response"]), {"selected_key": "save"})
        self.assertEqual((result["backend"], result["model"]), ("claude", "claude-sonnet-5-5"))
        self.assertEqual((result["prompt_eval_count"], result["eval_count"]), (500, 30))
        self.assertEqual(result["total_duration"], 2_500_000_000)
        self.assertEqual((result["cache_read_tokens"], result["cache_write_tokens"]), (90, 400))      # BUG-90: apart

        command, kwargs = cli.calls[0]
        self.assertEqual(kwargs["input"], "the prompt")                       # the prompt on stdin
        self.assertNotIn("ANTHROPIC_API_KEY", kwargs["env"])                  # the plan, never a key
        self.assertEqual(json.loads(command[command.index("--json-schema") + 1]), schema)
        self.assertEqual(command[command.index("--tools") + 1], "")           # no tools
        self.assertIn("--no-session-persistence", command)
        self.assertNotIn("--bare", command)                                   # --bare needs an API key

    def test_an_error_is_a_value_error(self):
        cli = FakeCli(claude_reply({}, is_error=True, subtype="error_during_execution", result="the model fell over"))
        with self.assertRaisesRegex(model_backend.ClaudeError, "fell over"):
            model_backend.claude_generate("p", {}, "plan", run=cli)
        with self.assertRaises(ValueError):
            model_backend.claude_generate("p", {}, "plan", run=FakeCli("", 1, "not logged in"))

    def test_the_plan_limit_pauses_the_call_and_it_is_asked_again(self):          # DEC-04
        import time
        reset = 1_760_000_000.0
        calls, slept, now = [], [], [reset - 120.0]

        def run(command, **kwargs):          # a fake Claude: the limit once, then an answer
            calls.append(kwargs["input"])
            if len(calls) == 1:
                return subprocess.CompletedProcess(command, 1, json.dumps(
                    {"type": "result", "subtype": "error", "is_error": True,
                     "result": f"Claude AI usage limit reached|{int(reset)}"}), "")
            return subprocess.CompletedProcess(command, 0, claude_reply({"ok": 1}), "")

        def sleep(seconds):
            slept.append(seconds)
            now[0] += seconds

        seen = []
        job = self.folder / "job"
        job.mkdir()
        original = model_backend.wait_for_plan_reset

        def watching(hit, settings, sleep_, clock_):
            def spy(seconds):
                seen.append(json.loads((job / model_backend.LIMIT_FILE).read_text(encoding="utf-8"))["message"])
                sleep_(seconds)
            return original(hit, settings, spy, clock_)

        with mock.patch.dict(os.environ, {"QE_JOB_DIR": str(job)}), \
                mock.patch.object(model_backend, "wait_for_plan_reset", watching):
            result = model_backend.claude_generate("p", {}, "plan", run=run, sleep=sleep, clock=lambda: now[0])
        self.assertEqual(json.loads(result["response"]), {"ok": 1}, "the same call was asked again and answered")
        self.assertEqual(calls, ["p", "p"], "the prompt is the same: it resumes, it does not start over")
        self.assertGreaterEqual(now[0], reset, "it waited for the reset")
        self.assertTrue(seen and seen[0] == "Claude limit reached, resumes at " + time.strftime(
            "%H:%M", time.localtime(reset + 30)), seen)
        self.assertFalse((job / model_backend.LIMIT_FILE).exists(), "the marker goes when it resumes")

    def test_without_a_reset_time_the_wait_is_the_configured_one_and_a_far_reset_fails(self):   # DEC-04
        slept, now = [], [0.0]
        hit = model_backend.ClaudeLimitReached("limit")
        model_backend.wait_for_plan_reset(hit, {"limit_wait_s": 90}, lambda s: (slept.append(s), now.__setitem__(0, now[0] + s)),
                                          lambda: now[0])
        self.assertEqual(sum(slept), 90)
        far = model_backend.ClaudeLimitReached("limit", resets_at=10 * 86400.0)
        with self.assertRaises(model_backend.ClaudeLimitReached):
            model_backend.wait_for_plan_reset(far, {"limit_max_wait_s": 3600}, lambda s: None, lambda: 0.0)
        self.assertEqual(model_backend.load_config()["claude"]["limit_wait_s"], 1800, "a sensible default is stored")

    def test_dec33_every_plan_limit_leaves_a_lasting_record_even_when_it_is_too_far_to_wait_for(self):
        job = self.folder / "hitjob"
        job.mkdir()
        with mock.patch.dict(os.environ, {"QE_JOB_DIR": str(job)}):
            far = model_backend.ClaudeLimitReached("limit", resets_at=10 * 86400.0)
            with self.assertRaises(model_backend.ClaudeLimitReached):
                model_backend.wait_for_plan_reset(far, {"limit_max_wait_s": 3600}, lambda s: None, lambda: 0.0)
            record = json.loads((job / model_backend.HIT_FILE).read_text(encoding="utf-8"))
            self.assertEqual((record["until"], record["guess"]), (10 * 86400.0 + 30, False), "written before it raised")
            self.assertFalse((job / model_backend.LIMIT_FILE).exists(), "no wait: no waiting marker")
            now = [0.0]
            model_backend.wait_for_plan_reset(model_backend.ClaudeLimitReached("limit"), {"limit_wait_s": 90},
                                              lambda s: now.__setitem__(0, now[0] + s), lambda: now[0])
            record = json.loads((job / model_backend.HIT_FILE).read_text(encoding="utf-8"))
            self.assertTrue(record["guess"], "no reset time from Claude: the wait is a guess")
            self.assertFalse((job / model_backend.LIMIT_FILE).exists(), "the waiting marker goes when it resumes")
            self.assertTrue((job / model_backend.HIT_FILE).exists(), "the hit record stays")
        source = inspect.getsource(model_backend)
        for name in ("QuotaReached", "usage.check", "Usage("):
            self.assertNotIn(name, source, "no usage check per call")

    def test_only_the_plan_limit_pauses_and_the_local_model_is_not_touched(self):          # DEC-04
        self.assertEqual(model_backend.plan_limit("Claude AI usage limit reached|1760000000"), (True, 1760000000.0))
        self.assertEqual(model_backend.plan_limit("the model fell over"), (False, None))
        self.assertTrue(model_backend.plan_limit("You've hit your limit - resets 3pm")[0])
        slept = []
        cli = FakeCli(claude_reply({}, is_error=True, subtype="error_during_execution", result="not logged in"))
        with self.assertRaises(model_backend.ClaudeError):
            model_backend.claude_generate("p", {}, "plan", run=cli, sleep=slept.append)
        self.assertEqual(slept, [], "another error does not wait")
        import inspect
        self.assertNotIn("plan_limit", inspect.getsource(model_backend.local_generate), "the local call never pauses")

    def test_a_token_or_rate_limit_is_not_the_plan_limit_and_does_not_wait(self):          # DEC-04
        for text in ("Prompt too long: token limit reached", "rate limit reached, try again", "context limit reached"):
            self.assertEqual(model_backend.plan_limit(text), (False, None), text)
            slept = []
            cli = FakeCli(claude_reply({}, is_error=True, subtype="error", result=text))
            with self.assertRaises(model_backend.ClaudeError) as caught:
                model_backend.claude_generate("p", {}, "plan", run=cli, sleep=slept.append)
            self.assertNotIsInstance(caught.exception, model_backend.ClaudeLimitReached)
            self.assertEqual((slept, len(cli.calls)), ([], 1), "asked once, never waited")
        for text in ("You've hit your limit", "5-hour limit reached", "Weekly limit reached", "Claude AI usage limit reached|1760000000"):
            self.assertTrue(model_backend.plan_limit(text)[0], text)

    def test_a_limit_that_stays_stops_after_the_capped_number_of_waits(self):               # DEC-04
        now = [1_000_000.0]
        slept = []
        cli = FakeCli(claude_reply({}, is_error=True, subtype="error", result="You've hit your limit"))

        def sleep(seconds):
            slept.append(seconds)
            now[0] += seconds

        with self.assertRaises(model_backend.ClaudeLimitReached):
            model_backend.claude_generate("p", {}, "plan", run=cli, sleep=sleep, clock=lambda: now[0])
        self.assertEqual(len(cli.calls), model_backend.MAX_LIMIT_WAITS + 1, "asked again after each wait, then it gives up")
        self.assertEqual(model_backend.MAX_LIMIT_WAITS, 4)

    def test_the_reset_time_reads_its_zone_and_a_24_hour_clock(self):                      # DEC-04
        import datetime
        import zoneinfo
        la = zoneinfo.ZoneInfo("America/Los_Angeles")
        now = datetime.datetime(2026, 11, 20, 10, 0, tzinfo=la).timestamp()
        got = model_backend.plan_limit("You've hit your limit - resets 3pm (America/Los_Angeles)", now)[1]
        self.assertEqual(got, datetime.datetime(2026, 11, 20, 15, 0, tzinfo=la).timestamp(), "3pm in that zone, today")
        got = model_backend.plan_limit("You've hit your limit - resets 3pm (Asia/Kolkata)", now)[1]
        kolkata = zoneinfo.ZoneInfo("Asia/Kolkata")
        self.assertEqual(datetime.datetime.fromtimestamp(got, kolkata).hour, 15, "the named zone, not the machine's")
        self.assertGreater(got, now)
        self.assertLessEqual(got - now, 86400)
        got = model_backend.plan_limit("You've hit your limit - resets 15:00 (America/Los_Angeles)", now)[1]
        self.assertEqual(got, datetime.datetime(2026, 11, 20, 15, 0, tzinfo=la).timestamp(), "a 24-hour clock")
        late = datetime.datetime(2026, 11, 20, 16, 0, tzinfo=la).timestamp()
        got = model_backend.plan_limit("You've hit your limit - resets 3:30pm (America/Los_Angeles)", late)[1]
        self.assertEqual(got, datetime.datetime(2026, 11, 21, 15, 30, tzinfo=la).timestamp(), "already past: tomorrow")
        self.assertEqual(model_backend.plan_limit("You've hit your limit - resets soon (Nowhere/None)")[1], None)
        got = model_backend.plan_limit("You've hit your limit - resets 3pm (Not/AZone)", now)[1]
        self.assertGreater(got, now, "an unknown zone falls back to the machine's own time")

    def test_free_json_without_a_schema(self):
        cli = FakeCli(json.dumps({"subtype": "success", "result": '```json\n{"a": 1}\n```', "usage": {}}))
        result = model_backend.claude_generate("p", "json", "plan", run=cli)
        self.assertEqual(json.loads(result["response"]), {"a": 1})
        self.assertNotIn("--json-schema", cli.calls[0][0])

    def test_the_usage_log_tells_claude_from_local(self):
        model_usage.record({"backend": "claude", "model": "claude-sonnet-5-5", "prompt_eval_count": 500,
                            "eval_count": 30, "cost_usd": 0.01}, "locator", "decide")
        model_usage.record({"model": "qwen", "prompt_eval_count": 900, "eval_count": 40}, "locator", "filter")
        lines = self.usage()
        self.assertEqual([line["backend"] for line in lines], ["claude", "local"])
        summary = model_usage.summarize(self.folder / "usage.jsonl")
        self.assertEqual(summary["by_backend"]["claude"]["total_tokens"], 530)
        self.assertNotIn("cost_usd", summary["by_backend"]["claude"])          # plan-based usage, no API price
        self.assertTrue(any(line.strip().startswith("claude:") and "plan-based usage" in line
                            for line in model_usage.summary_lines(summary)))

        # Every Claude call of the build, listed (claude_usage.json).
        usage = model_usage.claude_usage(self.folder / "usage.jsonl")
        self.assertEqual((usage["calls"], usage["total_tokens"]), (1, 530))
        self.assertEqual(usage["list"][0]["agent"], "locator")
        self.assertIn("1 call(s), ~530 tokens of plan-based usage", model_usage.claude_usage_lines(usage)[0])
        self.assertEqual(model_usage.claude_usage_lines(model_usage.claude_usage(self.folder / "none.jsonl")),
                         ["Claude: not used (plan-based usage: none)"])


class AgentsAskClaude(ConfigFile):

    CONFIG = {"activities": {"plan": {"use": "local", "escalate_to": "claude"},
                             "task_names": {"use": "claude"}}}

    def fake_claude(self, answer):
        def generate(prompt, schema, activity_name, config=None):
            self.asked.append(activity_name)
            return {"backend": "claude", "model": "claude-sonnet-5-5", "response": json.dumps(answer),
                    "prompt_eval_count": 100, "eval_count": 10}
        self.asked = []
        return mock.patch.object(model_backend, "claude_generate", side_effect=generate)

    def test_the_plans_last_attempt_goes_to_claude(self):
        with self.fake_claude({"pages": []}), mock.patch.object(plan_agent.requests, "post") as post:
            result = plan_agent.call_llm("prompt", {"type": "object"}, attempt=plan_agent.MAX_ATTEMPTS, steps=[1])
        post.assert_not_called()                                              # no Ollama call
        self.assertEqual((self.asked, result["backend"]), (["plan"], "claude"))
        self.assertEqual(self.usage()[0]["agent"], "plan")

    def test_task_names_from_claude(self):
        with self.fake_claude({"name": "Enter Shipping Address"}):
            self.assertEqual(keyword_groups.ask_model("prompt"), "Enter Shipping Address")
        self.assertEqual(self.asked, ["task_names"])


def element(key, text):
    return {"key": key, "tag": "a", "role": "link", "text": text, "accessible_name": text, "placeholder": "",
            "title": "", "nearby_text": "", "type": "", "href": "", "attributes": {},
            "selectors": [{"selector": f"#{key}", "kind": "id", "unique": True}],
            "scans": [1], "occurrences": [{"scan": 1}]}


class PickingModel:
    """A locator model that picks the first of its keys a prompt lists (none: NO_MATCH), and counts its calls."""

    def __init__(self, *keys):
        self.keys, self.calls = keys, 0

    def ask(self, prompt, schema=None, tokens=None, purpose=None, steps=None):
        self.calls += 1
        if schema and "matches" in schema.get("properties", {}):
            return {"matches": []}
        key = next((k for k in self.keys if f'"{k}"' in prompt), locator.NO_MATCH)
        return {"selected_key": key, "reason": "picked"}


class LocatorEscalation(unittest.TestCase):

    ELEMENTS = [element("searchOrders", "Search orders"), element("searchProducts", "Search products")]

    def locate(self, local, escalate=None):
        steps = locator.build_step_contexts({"steps": [
            {"step": 1, "action": "Click", "description": "Click on Search"}]}, {})
        with mock.patch("builtins.print"):
            return locator.locate_steps(local, steps, self.ELEMENTS, escalate=escalate)[0]

    def test_claude_decides_what_the_local_model_could_not(self):
        claude = PickingModel("searchProducts")
        result = self.locate(PickingModel(), claude)

        self.assertEqual(result["selected_key"], "searchProducts")
        self.assertEqual(result["escalated"], {"to": "claude", "accepted": True})
        self.assertTrue(claude.calls)
        self.assertTrue(all(d["by"] == "claude" for d in result["decisions"] if d.get("accepted")))
        self.assertIn("escalated to claude", [r["round"] for r in result["rounds"]])

    def test_claude_is_not_asked_when_the_local_model_found_it(self):
        claude = PickingModel("searchProducts")
        result = self.locate(PickingModel("searchOrders"), claude)
        self.assertEqual(result["selected_key"], "searchOrders")
        self.assertNotIn("escalated", result)
        self.assertEqual(claude.calls, 0)

    def test_without_escalation_as_before(self):
        result = self.locate(PickingModel())
        self.assertNotIn("selected_key", result)
        self.assertNotIn("escalated", result)

    def test_claude_is_asked_when_the_local_model_fails(self):
        # BUG-15: a local model error marked the step ERROR and Claude was never asked.
        class Failing(PickingModel):
            def ask(self, *args, **kwargs):
                self.calls += 1
                raise ValueError("model answer is not JSON")

        claude = PickingModel("searchProducts")
        result = self.locate(Failing(), claude)
        self.assertEqual(result["status"], "MATCH")
        self.assertEqual(result["selected_key"], "searchProducts")
        self.assertEqual(result["escalated"], {"to": "claude", "accepted": True})
        self.assertIn("local model failed", [r["round"] for r in result["rounds"]])
        self.assertTrue(any("the local model failed" in w for w in result.get("warnings", [])))

        result = self.locate(Failing())                  # nobody to ask: an error, as before
        self.assertEqual(result["status"], "ERROR")
        self.assertIn("model call failed", result["reason"])


MANUAL = """Test case: Change shipping country
Objective: Verify that a user can change the shipping country to the United States.
Preconditions: the user is not signed in.

Step | Action | Expected result
1 | Open the application. | The home page is shown.
2 | Click on Change your Shipping country. | The country list opens.
3 | Select “United States (English)” from the country dropdown | The currency is USD.
"""

GOOD = {"objective": "Verify that a user can change the shipping country to the United States.",
        "objective_written_by_model": False, "preconditions": ["the user is not signed in."],
        "steps": ["Open the application.", "Click on Change your Shipping country.",
                  "Select \"United States (English)\" from the country dropdown"],
        "expected_results": ["The home page is shown.", "The country list opens.", "The currency is USD."],
        "suggestions": [{"step": 3, "suggestion": "Select ||United States (English)|| from the country dropdown",
                         "why": "test data"}],
        "unclear": []}


class TestCaseWriter(ConfigFile):

    def answers(self, *answers):
        replies = iter(answers)
        self.prompts = []

        def ask_model(prompt, schema, attempt):
            self.prompts.append(prompt)
            return {"backend": "claude", "model": "claude-sonnet-5-5", "response": json.dumps(next(replies)),
                    "prompt_eval_count": 1, "eval_count": 1}
        return ask_model

    def test_steps_are_kept_as_written(self):
        self.assertEqual(writer.answer_problems(GOOD, MANUAL), [])          # quotes, case and bars aside
        reworded = dict(GOOD, steps=["Open the application.", "Click Change Shipping Country"])
        problems = writer.answer_problems(reworded, MANUAL)
        self.assertEqual(len(problems), 1)
        self.assertIn("step 2 is not in the test case as written", problems[0])

    def test_a_reworded_answer_is_asked_again_with_why(self):
        reworded = dict(GOOD, steps=["Launch the app"])
        answer, tries = writer.ask(MANUAL, self.answers(reworded, GOOD))
        self.assertEqual(answer, GOOD)
        self.assertEqual(len(tries), 2)
        self.assertIn("not in the test case as written", self.prompts[1])     # the second prompt says why
        self.assertEqual([line["agent"] for line in self.usage()], ["test_case", "test_case"])

    def test_nothing_kept_when_every_answer_rewords(self):
        answer, tries = writer.ask(MANUAL, self.answers(dict(GOOD, steps=["Launch the app"]),
                                                        dict(GOOD, steps=["Go home"])))
        self.assertIsNone(answer)
        self.assertTrue(all(t["problems"] for t in tries))

    def test_the_test_case_and_its_review(self):
        source = self.folder / "Change shipping.txt"
        source.write_text(MANUAL, encoding="utf-8")
        output = self.folder / "out" / "change.json"
        with mock.patch.object(writer, "ask", return_value=(GOOD, [{"attempt": 1, "problems": []}])), \
                mock.patch("builtins.print"):
            self.assertEqual(writer.main([str(source), str(output)]), 0)
            self.assertEqual(writer.main([str(source), str(output)]), 1)    # never overwritten

        test_case = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(list(test_case), ["objective", "preconditions", "steps", "expected_results"])
        self.assertEqual(test_case["steps"], GOOD["steps"])                  # the suggestion is not applied
        review = json.loads(output.with_name("change.review.json").read_text(encoding="utf-8"))
        self.assertEqual(review["suggestions"][0]["step"], 3)
        self.assertEqual(review["problems"], [])

    def test_word_and_excel_files_are_read(self):
        w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        docx = self.folder / "case.docx"
        with zipfile.ZipFile(docx, "w") as archive:
            archive.writestr("word/document.xml", (
                f'<w:document xmlns:w="{w}"><w:body><w:p><w:r><w:t>Objective: buy boots</w:t></w:r></w:p>'
                "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>1</w:t></w:r></w:p></w:tc>"
                "<w:tc><w:p><w:r><w:t>Click on Checkout</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
                "</w:body></w:document>"))
        self.assertEqual(writer.read_source(docx), "Objective: buy boots\n1 | Click on Checkout")

        s = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        xlsx = self.folder / "case.xlsx"
        with zipfile.ZipFile(xlsx, "w") as archive:
            archive.writestr("xl/workbook.xml", f'<workbook xmlns="{s}"><sheets><sheet name="Steps"/></sheets></workbook>')
            archive.writestr("xl/sharedStrings.xml", f'<sst xmlns="{s}"><si><t>Click on Add to Bag</t></si></sst>')
            archive.writestr("xl/worksheets/sheet1.xml", (
                f'<worksheet xmlns="{s}"><sheetData><row><c><v>1</v></c><c t="s"><v>0</v></c></row>'
                "</sheetData></worksheet>"))
        self.assertEqual(writer.read_source(xlsx), "# Sheet: Steps\n1 | Click on Add to Bag")

        with self.assertRaisesRegex(ValueError, "is read from"):
            writer.read_source(self.folder / "case.pdf")


if __name__ == "__main__":
    unittest.main()
