from pathlib import Path

from atlas.ingest.generate_log_file import main, make_support_log


def test_make_support_log_is_deterministic(tmp_path: Path):
    first = make_support_log(tmp_path / "first.log", n=20, seed=7)
    second = make_support_log(tmp_path / "second.log", n=20, seed=7)

    assert first.read_text(encoding="utf-8") == second.read_text(encoding="utf-8")
    assert len(first.read_text(encoding="utf-8").splitlines()) == 20


def test_main_generates_requested_line_count(tmp_path: Path, capsys):
    output = tmp_path / "support.log"

    main([str(output), "--lines", "3", "--seed", "7"])

    assert len(output.read_text(encoding="utf-8").splitlines()) == 3
    assert capsys.readouterr().out.startswith("support.log: 3 lines\n")
