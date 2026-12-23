"""
Writes made-up sample workbooks (not real test cases) in three common
layouts, for testing the reader: samples/step_rows.xlsx (one row per
step, merged id cells, title block above the header), samples/
one_row.xlsx (numbered steps in one cell; a notes sheet without a
header), samples/inline.csv (numbered steps on one line).
"""

import csv
from pathlib import Path

from openpyxl import Workbook

SAMPLES = Path(__file__).resolve().parent / "samples"


def step_rows(path):
    book = Workbook()
    sheet = book.active
    sheet.title = "Regression"
    sheet.append(["Web shop regression suite"])
    sheet.append(["Owner: QA team"])
    sheet.append(["TC ID", "Test Case Name", "Pre-Condition", "Step", "Step Description",
                  "Test Data", "Expected Result", "Priority"])
    tests = [
        ("TC-001", "Login with valid credentials", "User is registered", [
            ("Open the login page", "", "Login page is displayed"),
            ("Enter the email", "user@example.com", ""),
            ("Enter the password", "Secret#1", ""),
            ("Click the Sign In button", "", "My Account page is displayed"),
        ], "High"),
        ("TC-002", "Login with wrong password", "User is registered", [
            ("Open the login page", "", ""),
            ("Enter the email", "user@example.com", ""),
            ("Enter a wrong password", "wrong", ""),
            ("Click the Sign In button", "", "Error 'Invalid email or password' is shown"),
        ], "High"),
        ("TC-003", "Add a product to the basket", "", [
            ("Search for a product", "boots", "Search results are listed"),
            ("Open the first product", "", "Product page is displayed"),
            ("Select a size", "8", ""),
            ("Click Add to Basket", "", "Basket count increases by 1"),
        ], "Medium"),
        ("TC-004", "Change the delivery country", "", [
            ("Click the country selector in the header", "", "Country popup opens"),
            ("Choose United States from the country list", "United States", ""),
            ("Click Save", "", "Prices are shown in USD"),
        ], "Medium"),
    ]
    row = 4
    for test_id, title, pre, steps, priority in tests:
        first = row
        for n, (text, data, expected) in enumerate(steps, start=1):
            sheet.append([test_id if n == 1 else None, title if n == 1 else None,
                          pre if n == 1 else None, n, text, data, expected,
                          priority if n == 1 else None])
            row += 1
        for column in "ABC":
            sheet.merge_cells(f"{column}{first}:{column}{row - 1}")
    book.save(path)


def one_row(path):
    book = Workbook()
    sheet = book.active
    sheet.title = "Cases"
    sheet.append(["Test Case ID", "Summary", "Steps", "Expected Results", "Module"])
    sheet.append(["WEB-10", "Sort products by price",
                  "1. Open a category page\n2. Open the Sort dropdown\n3. Select Price Low to High",
                  "1. Category page is shown\n2. Sort options are listed\n3. Products are ordered by ascending price",
                  "Catalog"])
    sheet.append(["WEB-11", "Newsletter sign up with invalid email",
                  "1. Scroll to the footer\n2. Enter an invalid email in the newsletter field\n3. Click Sign Up",
                  "An error message asks for a valid email", "Footer"])
    # Exact duplicate of WEB-10 (case and spacing differ).
    sheet.append(["WEB-12", "Sort products by price",
                  "1. Open a category page\n2. Open the sort dropdown\n3. Select Price Low to High",
                  "1. Category page is shown\n2. Sort options are listed\n3. Products are ordered by ascending  price",
                  "Catalog"])
    # Near duplicate of WEB-11 (one word changed).
    sheet.append(["WEB-13", "Newsletter sign up with invalid email address",
                  "1. Scroll to the footer\n2. Enter an invalid email in the newsletter field\n3. Click Sign Up",
                  "An error message asks for a valid email", "Footer"])
    sheet.append(["SAP-01", "Display sales order in SAP",
                  "1. Log on to SAP GUI\n2. Run transaction VA03\n3. Enter the sales order number",
                  "Sales order details are displayed", "SAP"])
    notes = book.create_sheet("Notes")
    notes.append(["These cases were reviewed in sprint 12."])
    book.save(path)


def inline_csv(path):
    with open(path, "w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["Scenario", "Test Steps", "Expected"])
        writer.writerow(["Create a post through the API",
                         "1. Send POST /posts with a title 2. Send GET /posts/{id}",
                         "The post is returned with status 200"])
        writer.writerow(["Switch site currency",
                         "1. Open the home page 2. Open the region and currency menu 3. Pick Canada / CAD",
                         "Prices show CAD"])


if __name__ == "__main__":
    SAMPLES.mkdir(exist_ok=True)
    step_rows(SAMPLES / "step_rows.xlsx")
    one_row(SAMPLES / "one_row.xlsx")
    inline_csv(SAMPLES / "inline.csv")
    print(f"Samples written to {SAMPLES}")
