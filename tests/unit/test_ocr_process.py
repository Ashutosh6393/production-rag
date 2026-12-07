import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest

from app.ingestion.exceptions import ExtractionError
from app.ingestion.parsers.pdf import _recognize_page


def test_recognition_uses_separate_process_and_safe_arguments(tmp_path, monkeypatch):
    source = tmp_path / "scanned.pdf"
    run = Mock(return_value=subprocess.CompletedProcess(args=[], returncode=0, stdout=b"recognized text"))
    monkeypatch.setattr("app.ingestion.parsers.pdf.subprocess.run", run)
    result = _recognize_page(source, 2, "eng", tmp_path)
    assert result == "recognized text"
    args = run.call_args.args[0]
    assert args[0] == sys.executable and args[1] == "-I" and Path(args[2]).name == "ocr_worker.py"
    assert args[3:] == [str(source), "2", "eng", str(tmp_path)]
    assert run.call_args.kwargs["timeout"] == 60
    assert run.call_args.kwargs["stderr"] is subprocess.DEVNULL
    assert run.call_args.kwargs["check"] is True


@pytest.mark.parametrize("outcome", [
    subprocess.CalledProcessError(1, "private command", stderr=b"private document"),
    subprocess.TimeoutExpired("private command", 60),
    subprocess.CompletedProcess(args=[], returncode=0, stdout=b"\xff"),
    subprocess.CompletedProcess(args=[], returncode=0, stdout=b"a" * (1_000_001)),
])
def test_recognition_failure_never_exposes_child_details(tmp_path, monkeypatch, outcome):
    run = Mock(side_effect=outcome) if isinstance(outcome, Exception) else Mock(return_value=outcome)
    monkeypatch.setattr("app.ingestion.parsers.pdf.subprocess.run", run)
    with pytest.raises(ExtractionError) as error:
        _recognize_page(tmp_path / "secret.pdf", 0, "eng", None)
    assert "private" not in str(error.value)
    assert "secret.pdf" not in str(error.value)


def test_timeout_stops_the_child_process(tmp_path, monkeypatch):
    marker = tmp_path / "late-write.txt"
    script = tmp_path / "slow.py"
    script.write_text("import sys,time\nfrom pathlib import Path\ntime.sleep(1.5)\nPath(sys.argv[1]).write_text('late')\n", encoding="utf-8")
    monkeypatch.setattr("app.ingestion.parsers.pdf._OCR_WORKER_PATH", script, raising=False)
    monkeypatch.setattr("app.ingestion.parsers.pdf._OCR_TIMEOUT_SECONDS", 0.2, raising=False)
    with pytest.raises(ExtractionError):
        _recognize_page(marker, 0, "eng", None)
    time.sleep(1.7)
    assert not marker.exists()


def test_child_rechecks_page_size_before_recognition(monkeypatch):
    from types import SimpleNamespace

    from app.ingestion.parsers import ocr_worker

    page = Mock(rect=SimpleNamespace(width=100_000, height=100_000))
    document = MagicMock()
    document.__getitem__.return_value = page
    opener = MagicMock()
    opener.__enter__.return_value = document
    monkeypatch.setattr(ocr_worker.pymupdf, "open", Mock(return_value=opener))
    monkeypatch.setattr(sys, "argv", ["ocr_worker.py", "source.pdf", "0", "eng", ""])
    with pytest.raises(ValueError, match="size"):
        ocr_worker.main()
    page.get_textpage_ocr.assert_not_called()
