"""
The prompt registry (ARC-52, src/prompts/): the prompts moved into it read exactly as they were written in the
code, each has a version, and a model call's usage entry (ARC-53) records the prompt's id and version.
"""

import hashlib
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import locator_agent  # noqa: E402
import model_backend  # noqa: E402
import model_usage  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import prompt_inputs  # noqa: E402
import prompts  # noqa: E402

# sha256 of each prompt's text as it stood in locator_agent.py before it moved.
BEFORE = {
    "locator_filter": "98c303e7ef892ebc7aae4c4f3807f659d6ab0d7eca528f062d708efcd93a425a",
    "locator_decide": "38a8e7280412bf43605843fcdec468d8cf220bc5c0e8a01f70f4d6c9d4830fdb",
    "locator_choose": "fd63193adbeb2ef168580ec378657986f587acbf8b99dfd57aa6657af20f6e1c",
    "locator_reveal": "f8abef8ac2ddcbf3cf72e05df498953049cedaf1dc9aaf389f3e066197842d98",
    "plan_instructions": "a72ba66f07fd50941f5ded6c1933e2b6c28efa88760211567300549b013fd62e",
    "api_case_format": "ab1396f895da939310ff97b467fc4385eb5ded137921789bd423f9af0bd7ab58",
    "supervisor_rules": "85c1cb5b858f6bcc91f8fb195c765cc3aa92f0db4e03930bb8474e63a66e1e83",
    "model_system": "a05fca50478c611e27b3a858c3aca3dda635f3b994ef9cb21aec2713403baf30",
}
# sha256 of each prompt built inside a function (agent/tests/prompt_inputs.py: fixed inputs), computed on the code
# before its fixed text moved into src/prompts/ (ARC-52): the text sent is byte for byte the same.
BUILT_BEFORE = {
    "supervisor_route": "94b874a4f6808d8e21978a46b8276839f29208fd3eac4600cb569448816a97e9",
    "supervisor_plan": "5b3dbf392ba8455524236d2da6da4dd83e7959c33935226b41e6304512d2d217",
    "supervisor_locate": "6bd1bd238c2939c89226189749ab0d7184aea6b08d72fdc33c06344f2b60c46e",
    "supervisor_pages": "e3521296cf2c34063ea1ea8deb564c166813ee79351536572e0f949a250b0904",
    "supervisor_generate": "9669fd694b2e1ed5556bd3a049fd738dcf4ee7605079ab6d4e2b1ae126b515b6",
    "supervisor_run": "324702212839809e672ee29ce2f05f7e78d9a72b8672ce6eb1939ffbd0d4430a",
    "concrete_pages": "5d1fbadf5c8c7b4e04c189ef9d61271575f80e7b7025fd7eb681f31f0dc61d8b",
    "concrete_steps": "873ec45e11e02fabbdaeb55b64e97eb8e53944b5f618c81fd6ebd4592b247ff6",
    "concrete_steps_default_kinds": "c2a31fb7dc75ac82cb4e247f06ecb1dbe30649b9cc7207da9ee4fd1c5a81cf2c",
    "concrete_repair": "88abfb5ae777d6419bd9aaf2ddf0a2a008f3b18827c8e906abe3f655539272cf",
    "api_build": "dea0a712fe9277342fa103408375aa5662d22d937f505cb7810b73ee5d7c5c8c",
    "api_build_shared": "e8ae2c0e4b38925e81ea7e65941a0c6ffda91bfd2c385a966e76b9a82149f32f",
    "api_fix": "ce6ba894040c6ad3de242d2cb22377972915c9cb35ead8f125774c98124e93c3",
    "api_fix_context": "bd8955e7ef9d6c0650b896f214d5f7133d2c2ad8f520180ea33c916d571c64e7",
    "triage": "d41dae5acb286a9a75d00e358ff938a4e72d2911d1f739ebd032c15f83d41248",
    "triage_plain": "2c57c9bcee17635ee3270ff89e60c16a7ac904975695e10d9d184ffd64531992",
}


class PromptRegistry(unittest.TestCase):

    def test_the_moved_prompts_read_exactly_as_before(self):
        for prompt_id, digest in BEFORE.items():
            self.assertEqual(hashlib.sha256(prompts.text(prompt_id).encode()).hexdigest(), digest, prompt_id)
        self.assertEqual(locator_agent.FILTER_PROMPT, prompts.text("locator_filter"))
        self.assertEqual(locator_agent.DECIDE_PROMPT, prompts.text("locator_decide"))
        self.assertEqual(locator_agent.CHOOSE_PROMPT, prompts.text("locator_choose"))

    def test_the_constants_are_the_registry_texts_and_the_built_group_prompt_sends_the_registry_text(self):
        import api_requirements
        import framework_words
        import keyword_groups
        import local_Agent
        import supervisor
        self.assertEqual(local_Agent.agent_instructions, prompts.text("plan_instructions"))
        self.assertEqual(locator_agent.REVEAL_PROMPT, prompts.text("locator_reveal"))
        self.assertEqual(api_requirements.FORMAT_RULES, prompts.text("api_case_format"))
        self.assertEqual(supervisor.RULES, prompts.text("supervisor_rules"))
        self.assertEqual(model_backend.SYSTEM_PROMPT, prompts.text("model_system"))
        group = [{"description": "Enter {x} name"}, {"description": "Click Go"}]
        # What matters: group_prompt sends the registry's text, its framework words filled, with the page, the steps
        # and the arguments put in. (Its bytes depend on the framework's words, so no frozen hash.)
        for arguments, shown in ((["Name", "City"], "Name, City"), ([], "none")):
            built = keyword_groups.group_prompt(group, arguments, "Checkout")
            expected = framework_words.fill(prompts.text("keyword_group_name")).format(
                page="Checkout", steps="- Enter {x} name" + chr(10) + "- Click Go", arguments=shown)
            self.assertEqual(built, expected)
            self.assertIn("Page: Checkout", built)
            self.assertIn(f"Its arguments: {shown}", built)
            self.assertNotIn("{fw:", built)
            self.assertEqual(prompts.claim(built)["prompt_id"], "keyword_group_name")

    def test_the_plan_reveal_and_api_prompts_name_themselves_when_built(self):
        import api_requirements
        import local_Agent
        case = {"steps": [{"step": 1, "action": "click", "description": "Click Save"}]}
        self.assertEqual(prompts.claim(local_Agent.build_prompt(case, learned=False))["prompt_id"], "plan_instructions")
        self.assertEqual(prompts.claim(locator_agent.build_reveal_prompt({}, []))["prompt_id"], "locator_reveal")
        part = {"document": "d", "sections": ["s"], "text": "t"}
        built = api_requirements.build_prompt(part, "ops", {}, {"max_cases_per_call": 3, "environment_values_shown": False}, [])
        self.assertEqual(prompts.claim(built)["prompt_id"], "api_case_new")

    def test_the_prompts_built_in_functions_send_the_same_bytes_as_before_they_moved(self):
        built = prompt_inputs.built_prompts()
        self.assertEqual(set(built), set(BUILT_BEFORE))
        for name, digest in BUILT_BEFORE.items():
            self.assertEqual(hashlib.sha256(built[name].encode()).hexdigest(), digest, name)

    def test_fill_replaces_each_marker_once_and_leaves_what_a_value_holds(self):
        with tempfile.TemporaryDirectory() as folder:
            original = prompts.FOLDER
            (Path(folder) / "t.txt").write_text("a <<x>> b <<y>> {z} <<w>>", encoding="utf-8")
            prompts.text.cache_clear()
            prompts.FOLDER = Path(folder)
            try:
                self.assertEqual(prompts.fill("t", x="<<y>>", y="2"), "a <<y>> b 2 {z} <<w>>")
                self.assertEqual(prompts.fill("t"), "a <<x>> b <<y>> {z} <<w>>")
            finally:
                prompts.FOLDER = original
                prompts.text.cache_clear()

    def test_each_function_built_prompt_names_itself_when_built(self):
        import concrete_steps
        import supervisor
        from unittest import mock
        built = prompt_inputs.concrete_prompts()
        for name in ("concrete_pages", "concrete_steps", "concrete_repair"):
            self.assertEqual(prompts.claim(built[name])["prompt_id"], name)
        api = prompt_inputs.api_prompts()
        self.assertEqual(prompts.claim(api["api_build"])["prompt_id"], "api_case_new")
        self.assertEqual(prompts.claim(api["api_fix"])["prompt_id"], "api_case_fix")
        for stage, text in (("route", "supervisor_route"), ("run", "supervisor_run")):
            with mock.patch.object(supervisor, "stage_prompt", return_value=prompt_inputs.supervisor_prompts()[text]):
                sent = supervisor.prompt_for(stage, {}, None)
            self.assertEqual(prompts.claim(sent)["prompt_id"], text)
        prompt_inputs.triage_prompts()               # puts the portal's folder on the path
        from qeip.triage_agent import prompt_for
        group = {"items": [{"message": "x"}], "count": 1, "tests": ["t"], "category": "unclassified"}
        self.assertEqual(prompts.claim(prompt_for(group, {"unclassified": "none"}, prompts))["prompt_id"],
                         "triage_failure")

    def test_each_prompt_has_a_version_and_the_text_is_cached(self):
        for prompt_id in BEFORE:
            self.assertIsInstance(prompts.version(prompt_id), int)
        self.assertIs(prompts.text("locator_decide"), prompts.text("locator_decide"))
        with self.assertRaises(KeyError):
            prompts.sent("no_such_prompt", "text")

    def calls(self, *prompts_sent, status=200):
        """Each prompt sent through model_backend.ollama_call (a fake server), recorded; the usage lines."""
        class Answer:
            status_code = status

            def raise_for_status(self):
                if status >= 400:
                    raise ValueError(f"status {status}")

            def json(self):
                return {"model": "m", "prompt_eval_count": 1, "eval_count": 1, "response": "{}"}

        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "usage.jsonl"
            os.environ[model_usage.LOG_ENV] = str(log)
            try:
                for text in prompts_sent:
                    try:
                        result = model_backend.ollama_call(lambda *a, **k: Answer(), "http://x", {"prompt": text},
                                                           "locate", config={"local": {"retries": 0}})
                        model_usage.record(result, "locate", "choose")
                    except ValueError:
                        pass                  # a failed call is logged by the backend itself
            finally:
                del os.environ[model_usage.LOG_ENV]
            return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    def test_each_call_that_sends_a_registry_prompt_records_its_id_and_version(self):
        step = {"step": 1, "action": "click", "description": "Click Save"}
        built = locator_agent.build_choose_prompt(step, [])
        lines = self.calls(built, built, "not a registry prompt")      # the second is a retry (QwenClient.ask)
        expected = ("locator_choose", prompts.version("locator_choose"))
        self.assertEqual([(line["prompt_id"], line["prompt_version"]) for line in lines],
                         [expected, expected, (None, None)])

    def test_a_prompt_built_only_to_measure_it_names_no_other_call(self):
        step = {"step": 2, "action": "click", "description": "Click Send"}
        len(locator_agent.build_decide_prompt(step, []))            # as fits_one_decide_call does
        len(locator_agent.build_filter_prompt([step], [], 5))        # as base_prompt_length does
        lines = self.calls("another agent's prompt")
        self.assertEqual((lines[0]["prompt_id"], lines[0]["prompt_version"]), (None, None))

    def test_a_prompt_built_in_one_thread_and_sent_from_another_is_named(self):
        step = {"step": 3, "action": "click", "description": "Click Pay"}
        built = []
        worker = threading.Thread(target=lambda: built.append(locator_agent.build_decide_prompt(step, [])))
        worker.start()
        worker.join()
        self.assertEqual(self.calls(built[0])[0]["prompt_id"], "locator_decide")

    def test_a_failed_call_names_the_prompt_it_sent(self):
        step = {"step": 4, "action": "click", "description": "Click Back"}
        lines = self.calls(locator_agent.build_choose_prompt(step, []), status=400)
        self.assertEqual((lines[0]["done_reason"], lines[0]["prompt_id"]), ("error", "locator_choose"))


if __name__ == "__main__":
    unittest.main()
