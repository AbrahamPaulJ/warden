"""The audit trail is tamper-evident: any edit, insertion or deletion breaks the hash chain."""
import json

from warden.secrets import SecretBook
from warden.trace import Tracer, find_head, verify_trace


def _run(tmp_path):
    tr = Tracer(tmp_path, "run-1", SecretBook(), echo=False)
    for i in range(5):
        tr.emit("note", summary=f"step {i}")
    head = tr.head
    tr.close()
    return tmp_path / "run-1.jsonl", head


def test_intact_chain_verifies(tmp_path):
    path, head = _run(tmp_path)
    ok, msg = verify_trace(path)
    assert ok and head in msg
    assert find_head(path, head[:16]) == 5


def test_edited_line_is_detected(tmp_path):
    path, _ = _run(tmp_path)
    lines = path.read_text(encoding="utf-8").splitlines()
    rec = json.loads(lines[2])
    rec["summary"] = "nothing to see here"
    lines[2] = json.dumps(rec, ensure_ascii=False)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ok, msg = verify_trace(path)
    assert not ok and "line 4" in msg      # line 3 changed, so line 4's prev no longer matches


def test_deleted_line_is_detected(tmp_path):
    path, _ = _run(tmp_path)
    lines = path.read_text(encoding="utf-8").splitlines()
    del lines[1]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert not verify_trace(path)[0]
