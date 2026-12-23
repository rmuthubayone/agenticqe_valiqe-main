"""
Tests of keyword groups (keyword_groups.py): steps that fill one form
become one task keyword, keyword names lose the test data written into
them, the model's task names are checked; the generator and the page
publisher build and publish the tasks.

    python -m unittest discover -s agent\\tests -p "test_keyword_groups.py"
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import keyword_groups  # noqa: E402
import publish_engine  # noqa: E402
import robot_generator as generator  # noqa: E402
import test_model as m  # noqa: E402


def field(key, xpath, tag="input", role="textbox", name="", **extra):
    return {"key": key, "tag": tag, "role": role, "accessible_name": name or key, "xpath": xpath,
            "selectors": [{"selector": f"#{key}", "kind": "id"}], **extra}


SHIPPING = '//*[@id="dwfrm_shipping"]'

STEPS = [
    ("Click", "CLICK", 'Click on Checkout as guest', "Click Checkout As Guest",
     field("guest", '//*[@id="main"]/button[1]', tag="button", role="button")),
    ("Type", "INPUT", 'Type "Vignesh" in First Name field', "Type First Name",
     field("firstName", SHIPPING + "/div[1]/input[1]")),
    ("Type", "INPUT", 'Type "47W County Road 432" in Address1 field', "Type Address1",
     field("address1", SHIPPING + "/div[2]/input[1]")),
    ("Wait", "WAIT", 'Wait for "47W County Road 432, Gulliver MI 49840" to be displayed.',
     "Wait 47w County Road 432 Gulliver Mi 49840 Be",
     field("suggestion", SHIPPING + "/div[2]/div[1]/div[1]", tag="div", role="")),
    ("Click", "CLICK", 'Click on "47W County Road 432, Gulliver MI 49840" in the suggestions.', "Click Address",
     field("suggestion", SHIPPING + "/div[2]/div[1]/div[1]", tag="div", role="",
           name="47W County Road 432, Gulliver MI 49840")),
    ("Click", "CLICK", "Click on Save & Continue", "Click Save Shipping",
     field("submit", SHIPPING + "/div[3]/button[1]", tag="button", role="button")),
    # Payment: a field outside any id, fields in frames, a button in another form.
    ("Type", "INPUT", 'Type "4111111111111111" in Card Number field', "Type Card Number",
     field("cardNumber", "/html[1]/body[1]/div[1]/input[1]", frame='iframe[title="card"]')),
    ("Type", "INPUT", 'Type "737" in Security Code field', "Type Security Code",
     field("cvc", "/html[1]/body[1]/div[1]/input[1]", frame='iframe[title="cvc"]')),
    ("Click", "CLICK", "Click on Continue to Review Order", "Click Continue To Review Order",
     field("review", '//*[@id="main"]/div[9]/button[1]', tag="button", role="button")),
    ("Click", "CLICK", "Click on Place Order", "Click Place Order",
     field("place", '//*[@id="main"]/div[10]/button[1]', tag="button", role="button")),
    ("Read", "READ", "Read the 'Order Number'", "Read Order Number",
     field("orderNumber", '//*[@id="confirm"]/span[1]', tag="span", role="")),
]

ARGUMENTS = {
    "Type First Name": {"first_name": "Vignesh"},
    "Type Address1": {"address1": "47W County Road 432"},
    "Click Address": {"address": "47W County Road 432, Gulliver MI 49840"},
    "Type Card Number": {"card_number": "4111111111111111"},
    "Type Security Code": {"security_code": "737"},
}


def checkout():
    steps = [
        {"step": number, "action": action, "action_type": kind, "description": text,
         "capability": capability, "status": generator.LOCATED, "element": element}
        for number, (action, kind, text, capability, element) in enumerate(STEPS, 1)
    ]
    # A data step (test_data.py): its value may be another address.
    steps[4].update({"data_value": ARGUMENTS["Click Address"]["address"], "data_kind": "result"})
    page = lambda name: "Confirmation" if name == "Read Order Number" else "Checkout"   # noqa: E731
    pages = {}
    for _, _, _, capability, _ in STEPS:
        pages.setdefault(page(capability), []).append(
            {"name": capability, "arguments": list(ARGUMENTS.get(capability, {}))})
    plan = {
        "pages": [{"name": name, "components": [{"name": "Form", "capabilities": capabilities}]}
                  for name, capabilities in pages.items()],
        "test_mapping": [{"source_step": number, "capability": capability,
                          "arguments": ARGUMENTS.get(capability, {})}
                         for number, (_, _, _, capability, _) in enumerate(STEPS, 1)],
    }
    return {"steps": steps}, plan


class TestNames(unittest.TestCase):

    def test_test_data_leaves_the_name(self):
        clean = keyword_groups.clean_keyword_name
        self.assertEqual(clean("Wait 47w County Road 432 Gulliver Mi 49840 Be",
                               ["47W County Road 432, Gulliver MI 49840"], "WAIT"), "Wait For Text")
        self.assertEqual(clean("Type Western Boots In Search", ["Western Boots"], "INPUT"), "Type In Search")
        # A name without the value, a value of one short word: the name as it is.
        self.assertEqual(clean("Click Enter Keyword Or Item No. Field", ["Western Boots"]),
                         "Click Enter Keyword Or Item No. Field")
        self.assertEqual(clean("Click Size 6", ["6"]), "Click Size 6")

    def test_a_quoted_label_is_no_test_data(self):
        self.assertEqual(keyword_groups.quoted_values("Read the 'Order Number'"), [])
        self.assertEqual(keyword_groups.quoted_values('Type "someone@example.com" in the email field'),
                         ["someone@example.com"])
        self.assertEqual(keyword_groups.quoted_values('Wait for "47W County Road 432" to show'),
                         ["47W County Road 432"])

    def test_a_model_name_is_checked(self):
        valid = keyword_groups.valid_group_name
        self.assertEqual(valid("Enter Shipping Address", ["Vignesh"]), "")
        self.assertIn("verb", valid("Shipping Address Form", []))
        self.assertIn("2-5 words", valid("Enter", []))
        self.assertIn("test data", valid("Enter Vignesh Address", ["Vignesh"]))
        self.assertIn("words only", valid("Enter Address 432", []))

    def test_names_by_code(self):
        email = [{"action_type": "INPUT", "element": field("email", '//*[@id="login"]/input[1]')}]
        self.assertEqual(keyword_groups.group_name_by_code(email, ["EMAIL"]), "Enter Email")
        form = [{"action_type": "INPUT", "element": field("a", SHIPPING + "/input[1]")}]
        self.assertEqual(keyword_groups.group_name_by_code(form, ["A", "B", "C"]), "Enter Shipping Details")
        # BUG-11: an argument named in any script names the task by its whole words.
        self.assertEqual(keyword_groups.words_of("Prénom, Größe 42"), ["prénom", "größe", "42"])
        self.assertEqual(keyword_groups.group_name_by_code(email, ["prénom"]), "Enter Prénom")


class TestGroups(unittest.TestCase):

    def test_steps_that_fill_one_form_are_one_task(self):
        step_plan, _ = checkout()
        groups = keyword_groups.find_groups(step_plan["steps"], lambda step: "Checkout")

        self.assertEqual([[step["step"] for step in group] for group in groups], [
            [2, 3, 4, 5, 6],      # shipping: a suggestion clicked in its form, ended by its button
            [7, 8, 9],            # payment: fields in frames, its button outside their form
        ])

    def test_a_step_needing_its_own_pre_action_or_another_page_ends_a_task(self):
        numbers = lambda groups: [[step["step"] for step in group] for group in groups]   # noqa: E731
        step_plan, _ = checkout()
        steps = step_plan["steps"][:6]
        steps[2]["pre_actions"] = [{"key": "openAddress"}]

        # Its keyword opens the address field (every step of it needs that): a task's step still.
        self.assertEqual(numbers(keyword_groups.find_groups(steps, lambda step: "Checkout")), [[2, 3, 4, 5, 6]])

        # The same capability elsewhere without it: the test opens it before the call - no task.
        steps.append({**steps[2], "step": 20, "pre_actions": []})
        self.assertEqual(numbers(keyword_groups.find_groups(steps, lambda step: "Checkout")), [])

        # Another page: another task (a task of clicks only is none).
        page = lambda step: "Shipping" if step["step"] < 4 else "Checkout"   # noqa: E731
        self.assertEqual(numbers(keyword_groups.find_groups(step_plan["steps"][1:6], page)), [[2, 3]])

    def test_model_names_are_kept_and_checked(self):
        step_plan, plan = checkout()
        answers = iter(["EnterShippingAddress", "Enter 4111 Card"])   # camel case split
        with tempfile.TemporaryDirectory() as tmp:
            names_file = Path(tmp) / keyword_groups.NAMES_FILE
            names = keyword_groups.name_groups(step_plan, plan, names_file, ask=lambda prompt: next(answers))

            entries = list(names.values())
            self.assertEqual(entries[0], {"name": "Enter Shipping Address", "by": "model"})
            self.assertEqual(entries[1]["by"], "code")                     # the model's had a value
            self.assertEqual(entries[1]["rejected"]["name"], "Enter 4111 Card")

            # Named before: not asked again.
            again = keyword_groups.name_groups(step_plan, plan, names_file, ask=lambda prompt: 1 / 0)
            self.assertEqual(list(again.values())[0]["name"], "Enter Shipping Address")
            self.assertIn("model_error", list(again.values())[1])          # no model: the code's name


def two_address_forms():
    """One page, two address forms in one container: both tasks are named "Enter Address Details" by code."""

    rows = []
    for side in ("ship", "bill"):
        for n, part in enumerate(("Name", "City", "Zip"), 1):
            rows.append(("Type", "INPUT", f'Type "x" in {side} {part}', f"Type {side.title()} {part}",
                         field(f"{side}{part}", f'//*[@id="address"]/div[{n}]/input[1]'),
                         {f"{side}_{part.lower()}": "x"}))
        rows.append(("Click", "CLICK", f"Click Save {side}", f"Click Save {side.title()}",
                     field(f"{side}Save", f'//*[@id="address"]/div[4]/button[1]', tag="button", role="button"), {}))
    steps = [{"step": n, "action": a, "action_type": k, "description": d, "capability": c,
              "status": generator.LOCATED, "element": e} for n, (a, k, d, c, e, _) in enumerate(rows, 1)]
    plan = {"pages": [{"name": "Account", "components": [{"name": "Form", "capabilities": [
                {"name": c, "arguments": list(args)} for _, _, _, c, _, args in rows]}]}],
            "test_mapping": [{"source_step": n, "capability": c, "arguments": args}
                             for n, (_, _, _, c, _, args) in enumerate(rows, 1)]}
    return {"steps": steps}, plan


class TestGeneratedTasks(unittest.TestCase):

    def test_two_tasks_named_alike_are_told_apart_by_a_word(self):
        # RUL-01: the second task takes a word of what differs (its fields' names), never a number.
        step_plan, plan = two_address_forms()
        text, _, notes, parts = generator.build_suite({"name": "Address", "objective": "https://shop.example/"},
                                                      plan, step_plan, {"elements": []}, Path("address.json"))
        names = [part["name"] for part in parts["keywords"] if part["name"].startswith("Enter")]
        self.assertEqual(names, ["Enter Address Details", "Enter Address Details Bill"])
        self.assertFalse([n for n in notes if "by a number" in n], notes)

    def test_a_split_keyword_no_word_tells_apart_is_numbered_and_reported(self):
        # Two elements whose only difference is a single letter (#a, #b): no word differs, so a number, reported.
        steps = [{"step": n, "capability": "Verify Shown", "status": generator.LOCATED, "action_type": "VERIFY",
                  "description": "Verify shown", "element": {"key": "shown", "selectors": [
                      {"selector": f"#{letter}", "kind": "id", "unique": True}]}}
                 for n, letter in ((1, "a"), (2, "b"))]
        plan = {"pages": [{"name": "Home", "components": [{"name": "Main", "capabilities": [
                    {"name": "Verify Shown", "arguments": []}]}]}],
                "test_mapping": [{"source_step": n, "capability": "Verify Shown", "arguments": {}} for n in (1, 2)]}
        _, _, notes, parts = generator.build_suite({"name": "Shown", "objective": "https://shop.example/"},
                                                   plan, {"steps": steps}, {"elements": []}, Path("shown.json"))
        self.assertIn("Verify Shown Copy", [part["name"] for part in parts["keywords"]])
        self.assertIn("keyword 'Verify Shown Copy' is told apart from another by a clash word: no word of what differs "
                      "(element, field, step) does", notes)

    def build(self, group_names=None):
        step_plan, plan = checkout()
        return generator.build_suite({"name": "Checkout", "objective": "https://shop.example/"}, plan, step_plan,
                                     {"elements": []}, Path("checkout.json"), group_names)

    def test_the_test_calls_the_task_once(self):
        signature = keyword_groups.group_signature(checkout()[0]["steps"][1:6])
        text, data, _, parts = self.build({signature: {"name": "Enter Shipping Address", "by": "model"}})

        self.assertIn("    Enter Shipping Address    ${FIRST_NAME}    ${ADDRESS1}    ${ADDRESS}\n", text)
        self.assertIn("    Enter Card Number And Security Code    ${CARD_NUMBER}    ${SECURITY_CODE}\n", text)
        self.assertIn("    Click Place Order\n", text)                             # not a task's
        self.assertIn("    ${READ_ORDER_NUMBER}=    Read Order Number\n", text)    # a quoted label kept
        self.assertNotIn("    Type First Name    ${FIRST_NAME}", text)              # called by the task only
        # The task is a flow (publish level 2): it calls its page's methods (level 1), one per step.
        self.assertIn("Enter Shipping Address\n    [Arguments]    ${first_name}    ${address1}    ${address}\n"
                      "    Type First Name    ${first_name}\n"
                      "    Type Address1    ${address1}\n"
                      "    Wait For Text\n"
                      "    Click Address    ${address}\n"
                      "    Click Save Shipping\n", text)
        self.assertIn("\nClick Address\n    [Arguments]    ${address}\n"
                      "    ${item}=    Replace Variables    ${ADDRESS_ITEM}\n    Click As User    ${item}\n", text)
        for step_keyword in ("Type First Name", "Wait For Text", "Click Address", "Type Card Number"):
            self.assertIn(f"\n{step_keyword}\n", text)                       # each step a method of its page
        self.assertIn("\nClick Place Order\n    Click As User    ${PLACE}\n", text)   # the test calls it
        # The step comments stay, each above the task's call.
        self.assertIn("# Step 3: Type \"47W County Road 432\" in Address1 field", text)
        task_steps = [part for part in parts["steps"] if part.get("task") == "Enter Shipping Address"]
        self.assertEqual([part["keyword"] for part in task_steps], [None] * 4 + ["Enter Shipping Address"])

    def test_a_data_item_without_role_or_name_in_its_selector_is_found_by_its_text(self):
        text, _, _, _ = self.build()
        # Kept escaped in its locator, made the value's by Replace Variables.
        self.assertRegex(text, r'\$\{ADDRESS_ITEM\} +text=\\\$\{address\} >> visible=true >> nth=0\n')
        self.assertIn("    ${item}=    Replace Variables    ${ADDRESS_ITEM}\n    Click As User    ${item}\n", text)
        self.assertNotIn("No locator for the data value", text)

    def test_published_tasks_call_the_published_keywords(self):
        _, data, _, parts = self.build()
        with tempfile.TemporaryDirectory() as tmp:
            generated, output = Path(tmp) / "generated", Path(tmp) / "Apps"
            for test in ("checkout_a", "checkout_b"):
                (generated / test).mkdir(parents=True)
                (generated / test / "generated_test.parts.json").write_text(
                    json.dumps({**parts, "test_case": "", "data": data}), encoding="utf-8")

            publish_engine.publish("shop", "Shop", generated, output, "generated_test", ["robot"])
            page = (output / "shop" / "Pages" / "Resources" / "ShopCheckoutPage.resource").read_text(encoding="utf-8")
            test = (output / "shop" / "Tests" / "generated" / "checkout_a.robot").read_text(encoding="utf-8")
            self.assertEqual(page.count("\nEnter Card Number And Security Code\n"), 1)     # one per page
            self.assertIn("    Web Fill    ShopCheckoutPage.cardNumberElement    ${card_number}\n", page)
            # The flow calls the page's method (publish level 2 on level 1).
            self.assertIn("\nType Card Number\n", page)
            self.assertIn("    Type Card Number    ${card_number}\n", page)
            self.assertIn("    ShopCheckoutPage.Enter Card Number And Security Code    ${card_number}    ${security_code}\n",
                          test)
            self.assertNotIn("ShopCheckoutPage.Type Card Number", test)

    def test_a_step_keyword_the_test_calls_itself_stays(self):
        step_plan, plan = checkout()
        # Type First Name again after the order: outside any task.
        step_plan["steps"].append({**step_plan["steps"][1], "step": 12})
        plan["test_mapping"].append({"source_step": 12, "capability": "Type First Name",
                                     "arguments": {"first_name": "Vignesh"}})
        text, _, _, _ = generator.build_suite({"name": "Checkout", "objective": "https://shop.example/"}, plan,
                                              step_plan, {"elements": []}, Path("checkout.json"))

        self.assertIn("\nType First Name\n    [Arguments]    ${first_name}\n", text)
        self.assertIn("    Type First Name    ${FIRST_NAME_FIELD}\n", text)      # NEW-140: a word, no number
        self.assertIn("\nType Address1\n", text)                       # a method of its page; its flow calls it

    def test_an_argument_two_steps_share_is_renamed(self):
        bodies = {"Type Name": {"arguments": ["name"], "notes": [], "ops": [m.op("fill", m.loc("FIRST"), m.var("name"))]},
                  "Type Last": {"arguments": ["name"], "notes": [], "ops": [m.op("fill", m.loc("LAST"), m.var("name"))]}}
        task = {"steps": [{"step": 1, "capability": "Type Name"}, {"step": 2, "capability": "Type Last"}]}

        # The second step's own is named by a word of what differs (its step's name), not a number (RUL-01).
        self.assertEqual(generator.task_lines(task, bodies), [
            "    [Arguments]    ${name}    ${name_last}",
            "    Fill Text    ${FIRST}    ${name}",
            "    ${name}=    Set Variable    ${name_last}",
            "    Fill Text    ${LAST}    ${name}",
        ])

    def test_an_argument_shared_by_steps_alike_is_numbered_and_reported(self):
        import model_builder
        body = {"arguments": ["name"], "notes": [], "ops": [m.op("fill", m.loc("FIRST"), m.var("name"))]}
        task = {"steps": [{"step": 1, "capability": "Type Name"}, {"step": 2, "capability": "Type Name"}]}
        numbered = []
        params, _ = model_builder.task_ops(task, {"Type Name": body}, numbered)
        self.assertEqual(params, ["name", "name_copy"], "the same step twice: no word differs")
        self.assertEqual(numbered, [("parameter", "name_copy")])


class NoRealAddressesInTests(unittest.TestCase):
    def test_every_address_in_the_tests_is_an_example_one(self):
        """SEC-109: personal data in a tracked file travels to every clone; samples use reserved example domains."""
        import re
        pattern = re.compile(r"[\w.+-]{2,}@([a-z][\w-]+(?:\.[a-z][\w-]*)+)", re.I)   # a sample like a@b.com is no one
        here = Path(__file__).resolve().parent
        files = (sorted(here.glob("*.py")) + sorted((here.parent / "intelligence" / "tests").glob("*.py"))
                 + sorted((here.parents[1] / "docs").rglob("*.md")))
        real = []
        for path in files:
            for domain in pattern.findall(path.read_text(encoding="utf-8", errors="replace")):
                labels = domain.lower().split(".")
                if not (labels[-1] in ("example", "test", "invalid") or "example" in labels or len(labels[0]) == 1
                        or domain.startswith("pytest.")):
                    real.append(f"{path.name}: {domain}")
        self.assertEqual(real, [])


if __name__ == "__main__":
    unittest.main()
