"""
Data column names: the column of a test's data file each value is read from, named from the test case's own words
for what the step reads (NEW-126), so the same test case gives the same columns in every build; a column another
value has is told apart by a word of the step, a number only when none does. model_builder names a test's data
with these (and re-exports them).

Usage:
    from data_column_names import column_words, data_columns
    wanted = {"SEARCH": column_words(step, "search_term", "C-1")}
    data_columns(wanted, numbered)          -> {"SEARCH": "Search"}
"""

import clash_words
from qe_common import split_identifier


# Steps whose value is the text the test case looks for, not data it enters (column_words).
CHECKED_TEXT_ACTIONS = {"VERIFY", "WAIT"}


def column_words(step, argument, value, count=1):
    """
    (words, other words) of the data column a step's value is read from (NEW-126): the test case's own words for
    what the step reads, so the same test case gives the same column in every build, whatever the plan calls its
    argument - the quoted label that is not the value ('Enter "C-1" in the "Search" field' -> search), else the
    step's words naming what it acts on, in its order ('Click on the customer "C-1"' -> customer), else its words
    left without the value, the action word and sentence words ('Verify "Done" is shown' -> shown); the argument's
    own words when the step gives several values or no word is left. other words: the step's readable words the
    column has not, and the text a check looks for, to tell two columns apart (data_columns).
    """

    from local_Agent import remove_value, target_words
    from keyword_groups import FILLER_WORDS, words_of
    from qe_common import REFERENCE_CUE_WORDS, STATEMENT_WORDS, STOPWORDS, extract_quoted_phrases, language_words

    description = str(step.get("description") or "")
    value = str(value or "")
    rest = remove_value(description, value) if value else description
    action = set(words_of(step.get("action")))
    # Words of the sentence, not of what it reads (language words, a project extends them); a control kind stays.
    sentence = (action | set(FILLER_WORDS) | set(STATEMENT_WORDS) | set(REFERENCE_CUE_WORDS)
                | (set(STOPWORDS) - set(language_words("target_noise"))))
    ordered = [w for w in dict.fromkeys(clash_words.readable(rest)) if w not in sentence]
    found = []
    if count == 1:
        # A quoted text with no readable word (a record id, a number) is data, never a label.
        labels = [q for q in extract_quoted_phrases(description)
                  if q.strip().lower() != value.strip().lower() and clash_words.readable(q)]
        found = words_of(labels[0]) if labels else []
        if not found:
            fact = {"description": description, "value": value, "action": step.get("action") or "",
                    "operation_value": ""}
            target = set(target_words(fact))
            found = [w for w in ordered if w in target] or ordered
    found = found or words_of(split_identifier(argument))
    others = [w for w in ordered if w not in found]
    if str(step.get("action_type") or "").upper() in CHECKED_TEXT_ACTIONS:
        # What a check looks for is the test case's own text (never an entered value, which is test data).
        others += [w for w in clash_words.readable(value) if w not in found and w not in sentence]
    return found, list(dict.fromkeys(others))


def data_columns(wanted, numbered=None):
    """
    {data variable: column} from column_words, in the order given: a column another value has is told apart by the
    step's other words, a number only when none does (added to numbered, a list, when given). The data file's own
    columns (publish_data.FIXED_COLUMNS) are never taken.
    """

    from publish_data import FIXED_COLUMNS

    taken = {column.lower() for column in FIXED_COLUMNS}
    columns = {}
    for name, (found, others) in wanted.items():
        base = " ".join(w[:1].upper() + w[1:] for w in found)
        column, by_number = clash_words.distinct(base, lambda c: c.lower() in taken, [others] if others else [])
        if by_number and numbered is not None:
            numbered.append(("data column", column))
        taken.add(column.lower())
        columns[name] = column
    return columns


def data_variable(name, column, used, plain=(), numbered=None, first=None):
    """
    The data variable of a step using argument `name`, which several steps use (NEW-140): the name itself while no
    step has it, else the name with a word of the step (column: column_words' (words, other words) - what it reads,
    the text it checks, its other words), those the step that has the name lacks first; never another argument's
    name (plain); a number only when no word tells it apart (added to numbered, a list, when given). used: the
    variables steps have so far (added to); first: {name: the words of the step that has it} (added to).
    """

    found, others = column
    first = {} if first is None else first
    said = first.setdefault(name, set(found) | set(others)) if name not in used else first.get(name, set())
    words = list(dict.fromkeys(list(found) + list(others)))
    hints = [[w] for w in words if w not in said] + [[w] for w in words if w in said]
    variable, by_number = clash_words.distinct(name, lambda n: n in used or (n != name and n in plain), hints,
                                               style="upper")
    if by_number and numbered is not None:
        numbered.append(("data", variable))
    used.add(variable)
    return variable
