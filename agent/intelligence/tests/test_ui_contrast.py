"""
Status colours used as text (UX-37): each text colour of ui/css/app.css reaches 4.5:1 (WCAG AA for small text) on
the surfaces it is written on, in the light and the dark theme. Read from the stylesheet's own tokens.

Run (agent/intelligence/tests):
    python -m unittest test_ui_contrast
"""

import re
import unittest

import helpers

CSS = (helpers.PLATFORM / "ui" / "css" / "app.css").read_text(encoding="utf-8")
STATUS = ("ok", "warn", "bad", "info")
MOST_AA = 4.5


def block(start):
    """The text of the first {...} block whose selector line starts with start."""
    i = CSS.index(start)
    return CSS[CSS.index("{", i) + 1:CSS.index("\n}", i)]


def tokens(text):
    return dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", text))


def rgba(value, under):
    m = re.fullmatch(r"rgba\((\d+),(\d+),(\d+),([\d.]+)\)", value.replace(" ", ""))
    if not m:
        return value_rgb(value)
    r, g, b, a = int(m[1]), int(m[2]), int(m[3]), float(m[4])
    return tuple(a * c + (1 - a) * u for c, u in zip((r, g, b), under))


def value_rgb(value):
    value = value.strip()
    return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))


def luminance(rgb):
    def f(c):
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (f(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def ratio(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def resolve(name, theme):
    value = theme[name]
    while value.startswith("var("):
        value = theme[value[4:-1]]
    return value


class StatusTextContrastTests(unittest.TestCase):
    def check(self, label, extra):
        theme = {**tokens(block(":root{")), **tokens(block(extra))}
        panel = value_rgb(resolve("--panel", theme))
        # the cards (panel) and the raised notes and rows; the text sits in them, not on the bare page
        surfaces = {"panel": panel, "raised": value_rgb(resolve("--panel-2", theme))}
        for kind in STATUS:
            text = value_rgb(resolve(f"--{kind}-text", theme))
            fills = dict(surfaces)
            if kind == "ok":                      # the finished setup step's number sits on the soft fill
                fills["soft fill"] = rgba(resolve(f"--{kind}-soft", theme).replace(" ", ""), panel) \
                    if theme[f"--{kind}-soft"].startswith("rgba") else value_rgb(resolve(f"--{kind}-soft", theme))
            for where, under in fills.items():
                with self.subTest(theme=label, colour=kind, on=where):
                    self.assertGreaterEqual(ratio(text, under), MOST_AA)

    def test_light_theme(self):
        self.check("light", ":root{")

    def test_dark_theme(self):
        self.check("dark", ':root[data-theme="dark"]{')

    def test_dark_theme_by_the_systems_choice(self):
        theme_light = tokens(block(":root{"))
        media = CSS[CSS.index("@media (prefers-color-scheme: dark){"):]
        auto = tokens(block(':root:not([data-theme="light"]){') if ':root:not([data-theme="light"]){' in media else "")
        self.assertEqual({k: v for k, v in auto.items() if k.endswith("-text") and k[2:-5] in STATUS},
                         {k: v for k, v in tokens(block(':root[data-theme="dark"]{')).items()
                          if k.endswith("-text") and k[2:-5] in STATUS}, "the same colours as the chosen dark theme")
        self.assertTrue(theme_light)

    def test_no_status_colour_is_written_as_text_colour(self):
        bare = re.compile(r"(?<![-\w])color:\s*var\(--(?:ok|warn|bad|info)\)")
        import pathlib
        files = list((helpers.PLATFORM / "ui").rglob("*.css")) + list((helpers.PLATFORM / "ui").rglob("*.js"))
        found = [f.name for f in files if bare.search(pathlib.Path(f).read_text(encoding="utf-8"))]
        self.assertEqual(found, [], "text uses --ok-text, --warn-text, --bad-text, --info-text; the plain ones are borders")


if __name__ == "__main__":
    unittest.main()
