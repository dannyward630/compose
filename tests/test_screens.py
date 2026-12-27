import hermetic  # first: no test sees the real home
import os, sys, unittest
from pathlib import Path
os.environ["HERDR_ENV"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import fc_screens

RULE = "─" * 100
CLAUDE_TRUST = f"""me@mac shop % claude

{RULE}
 Trust this folder?

 /Users/me/shop

 Files here can run code without asking. Learn more: https://code.claude.com/docs/en/permissions

 ❯ No, exit
   Yes, I trust this folder

 enter to confirm · esc to cancel
"""
BYPASS = f"{RULE}\n  WARNING: Claude Code running in Bypass Permissions mode\n\n  Read this.\n\n  ❯ No, exit\n    Yes, I accept\n\n  enter to confirm · esc to cancel\n"
MCP = f"{RULE}\n  New MCP server found in this project: notes\n\n    Use this MCP server\n  ❯ Continue without using this MCP server\n\n  enter to confirm · esc to reject\n"
IMPORTS = f"""{RULE}
  Allow external CLAUDE.md file imports?

  External imports:
    /Users/me/notes.md

  ❯ No, disable external imports
    Yes, allow external imports

  enter to confirm · esc to disable
"""
CODEX_TRUST = """  Folder access
  /Users/me/shop

  Trust this folder? Codex can read, edit, and run files here, subject to your permission settings. Folder settings
  can run code automatically, even without a model request. Continue only if you trust these files. Your trust
  decision will be saved.

› 1. Trust and continue
  2. Quit

  enter continue · esc quit
"""
CODEX_SIGN_IN = "  Sign in with ChatGPT to use Codex as part of your paid plan\n\n> 1. Sign in with ChatGPT\n  2. Sign in with Device Code\n\n  Press enter to continue\n"
PI_TRUST = f"""{RULE}

 Trust project folder?
 /Users/me/shop

 This allows pi to load .pi settings and resources, install missing project packages, and execute project extensions.

 → Trust
   Trust parent folder (/Users/me)
   Do not trust

 ↑↓ navigate  enter select  escape/ctrl+c cancel

{RULE}
"""
BOX = f"{RULE}\n❯ \n{RULE}\n  Opus 5.6 | effort: medium\n  ⏵⏵ auto mode on (shift+tab to cycle)"
SIGNED_OUT = BOX + "      Not logged in · run /login\n"
DIALOGS = {"trust": CLAUDE_TRUST, "bypass": BYPASS, "mcp": MCP, "imports": IMPORTS, "codex": CODEX_TRUST, "codex sign-in": CODEX_SIGN_IN, "pi": PI_TRUST}


class Known(unittest.TestCase):
    def test_each_screen_is_named_with_the_folder_it_shows(self):
        shop = {"folder": "/Users/me/shop"}
        for text, want in ((CLAUDE_TRUST, {"ask": "trust", "program": "claude", **shop}), (BYPASS, {"ask": "bypass", "program": "claude"}),
                           (MCP, {"ask": "mcp", "program": "claude"}), (IMPORTS, {"ask": "imports", "program": "claude"}),
                           (SIGNED_OUT, {"ask": "sign_in", "program": "claude"}), (CODEX_TRUST, {"ask": "trust", "program": "codex", **shop}),
                           (CODEX_SIGN_IN, {"ask": "sign_in", "program": "codex"}), (PI_TRUST, {"ask": "trust", "program": "pi", **shop})):
            with self.subTest(want):
                self.assertEqual(fc_screens.known(text), want)

    def test_the_same_words_above_a_prompt_or_inside_another_question_are_no_question(self):
        for name, text in {**DIALOGS, "signed out": SIGNED_OUT}.items():
            with self.subTest(name):
                self.assertIsNone(fc_screens.known(text + BOX))
                self.assertIsNone(fc_screens.known(text + "me@mac shop % \n"))
        self.assertIsNone(fc_screens.known(CLAUDE_TRUST.replace(" Trust this folder?", " It asks:\n Trust this folder?")))
        self.assertIsNone(fc_screens.known(""))

    def test_a_folder_that_may_not_be_the_whole_answer_is_left_out(self):
        for shown in ("/Users/me/a-long-\n name", "/Users/…/shop", "/Users/me/a-long-na...", "shop", "/Users/me/shop\n\n Trusting will apply to the repository root:\n /Users/me"):
            for text, program in ((CLAUDE_TRUST, "claude"), (CODEX_TRUST, "codex"), (PI_TRUST, "pi")):
                with self.subTest(shown, program=program):
                    self.assertEqual(fc_screens.known(text.replace("/Users/me/shop", shown)), {"ask": "trust", "program": program})
