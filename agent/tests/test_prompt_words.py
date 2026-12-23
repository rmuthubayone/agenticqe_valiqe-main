"""
RUL-22: every model prompt speaks the project's own framework. Each prompt of the build (plan, locate, task names,
the supervisor's checks) is rendered for each supported framework from a recorded build's files
(fixtures/recorded_build/), and none holds another framework's words; the supervisor reads the project's own
generated code, never Robot lines for a Playwright project.

    python -m unittest agent.tests.test_prompt_words -v
"""

import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import framework_words  # noqa: E402
import keyword_groups  # noqa: E402
import local_Agent  # noqa: E402
import locator_agent  # noqa: E402
import supervisor  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "recorded_build"
FRAMEWORKS = ("robot", "playwright-ts", "playwright-js", "playwright-py")
# Words of one framework family a prompt of another must never hold.
FAMILY = {"robot": ("Robot", "Browser library", "keyword", "keywords"),
          "playwright": ("Playwright", "TypeScript", "JavaScript", "page method", "page methods")}


def fixture(name):
    return json.loads((FIXTURE / name).read_text(encoding="utf-8"))


def prompts():
    """{name: text} of every prompt, rendered for the framework FRAMEWORK_ENV names."""

    case = fixture("test_case.json")
    step_plan = fixture("step_plan.json")
    plan = fixture("capability_plan.json")
    model = fixture("expected_robot/generated_test.parts.json")
    steps = step_plan["steps"]
    step = next(s for s in steps if s.get("element"))
    candidates = [dict(step["element"], key="e1"), {"key": "e2", "tag": "a", "text": "Other", "selectors": []}]
    elements = supervisor.Elements(FIXTURE / "merged_elements.json")
    parts = supervisor.code_parts(model)
    failing = {"result": "FAIL", "failure": {"message": "element not found"},
               "steps": [{"step": steps[1]["step"], "status": "FAIL", "call": model["steps"][1]["keyword"]}]}
    known = [("Enter Email", "INPUT", steps[1]["description"])]
    existing = [{"name": "Enter Email", "action_type": "INPUT", "page": "Sign In"}]
    fill = framework_words.fill
    return {
        "plan": local_Agent.build_prompt(case, known=known, existing=existing, learned=False),
        "locate filter": locator_agent.build_filter_prompt([step], candidates, 2),
        "locate decide": locator_agent.build_decide_prompt(step, candidates),
        "locate choose": locator_agent.build_choose_prompt(step, candidates),
        "task name": keyword_groups.group_prompt(steps[:2], ["email"], "Sign In"),
        "check plan": fill(supervisor.plan_prompt(case["steps"], plan, set())),
        "check locate": fill(supervisor.locate_prompt(step_plan, elements, set())),
        "check pages": fill(supervisor.pages_prompt(plan, step_plan, {}, set())),
        "check generate": fill(supervisor.generate_prompt(parts, step_plan, elements, set())),
        "check run": fill(supervisor.run_prompt(failing, step_plan, parts, elements, set())),
    }


def found(word, text):
    return re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", text, re.I)


class PromptWords(unittest.TestCase):

    def test_each_prompt_holds_its_own_frameworks_words_only(self):
        for framework in FRAMEWORKS:
            own = framework_words.words(framework)
            family = "robot" if framework == "robot" else "playwright"
            foreign = [w for f, words in FAMILY.items() if f != family for w in words]
            # The other frameworks' own words (a Python project never says TypeScript), unless this one shares them.
            foreign += [w for other in FRAMEWORKS if other != framework
                        for w in framework_words.words(other).values()
                        if not any(w.lower() in mine.lower() for mine in own.values())]
            with mock.patch.dict(os.environ, {framework_words.FRAMEWORK_ENV: framework}):
                rendered = prompts()
            for name, text in rendered.items():
                with self.subTest(framework=framework, prompt=name):
                    self.assertNotIn("{fw:", text, "every framework word is filled")
                    self.assertEqual([w for w in foreign if found(w, text)], [])
            self.assertIn(own["framework"], rendered["plan"])
            self.assertIn(own["units"], rendered["plan"].lower())
            self.assertIn(own["framework"], rendered["task name"])

    def test_the_supervisor_reads_the_projects_own_code(self):
        model = fixture("expected_robot/generated_test.parts.json")
        with mock.patch.dict(os.environ, {framework_words.FRAMEWORK_ENV: "playwright-ts"}):
            parts = supervisor.code_parts(model)
        lines = "\n".join(line for k in parts["keywords"] for line in k.get("lines") or [])
        self.assertIn("this.locate(", lines)
        self.assertNotIn("${", lines, "no Robot variables")
        with mock.patch.dict(os.environ, {framework_words.FRAMEWORK_ENV: "playwright-py"}):
            lines = "\n".join(line for k in supervisor.code_parts(model)["keywords"] for line in k.get("lines") or [])
        self.assertIn("self.locate(", lines)
        with mock.patch.dict(os.environ, {framework_words.FRAMEWORK_ENV: "robot"}):
            lines = "\n".join(line for k in supervisor.code_parts(model)["keywords"] for line in k.get("lines") or [])
        self.assertIn("${", lines, "a Robot project reads its keyword lines")

    def test_the_build_names_its_framework_for_every_stage(self):
        import orchestrator
        with mock.patch.dict(os.environ, {}), mock.patch.object(orchestrator, "run_with_discovery",
                                                                 side_effect=SystemExit(0)), \
                mock.patch("builtins.print"):
            with self.assertRaises(SystemExit):
                orchestrator.main(["--test-case", str(FIXTURE / "test_case.json"), "--framework", "shop",
                                   "--framework-targets", "playwright-py", "--run", "none"])
            self.assertEqual(os.environ.get(framework_words.FRAMEWORK_ENV), "playwright-py")


if __name__ == "__main__":
    unittest.main()
