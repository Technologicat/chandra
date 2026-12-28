"""Tests for `chandra search` (the concordance engine)."""

import subprocess
import sys
from pathlib import Path

import pytest

from chandra import cli, pngchunks
from chandra.concordance import _contains, _matches, _split_a1111, extract_prompts

SAMPLES_DIR = Path(__file__).resolve().parent.parent / "00_stuff"


def _make_png(path: Path, parameters: str) -> Path:
    """A minimal valid-enough PNG carrying a `parameters` text chunk (no real IDAT needed for reads)."""
    ihdr = pngchunks.Chunk(b"IHDR", (8).to_bytes(4, "big") + (8).to_bytes(4, "big") + b"\x08\x06\x00\x00\x00")
    chunks = [ihdr, pngchunks.make_text_chunk("parameters", parameters), pngchunks.Chunk(b"IEND", b"")]
    pngchunks.write_file(path, chunks)
    return path


# --------------------------------------------------------------------------------
# Unit: A1111 split, smart-case, matching

def test_split_a1111():
    text = "a starfleet captain\nNegative prompt: blurry, bad\nSteps: 4, Sampler: euler"
    assert _split_a1111(text) == ("a starfleet captain", "blurry, bad")


def test_split_a1111_no_negative():
    assert _split_a1111("just a cat\nSteps: 4, Seed: 1") == ("just a cat", "")


def test_smart_case_contains():
    assert _contains("cat", "a Cat sat", ignore_case=False)      # lowercase frag → case-insensitive
    assert not _contains("Cat", "a cat sat", ignore_case=False)  # uppercase present → case-sensitive
    assert _contains("Cat", "a Cat sat", ignore_case=False)
    assert _contains("Cat", "a cat sat", ignore_case=True)       # -i overrides


def test_fragment_match_is_anded_order_independent_substring():
    # "cat photo" matches "photocatalytic" — both fragments occur as substrings, order-free.
    assert _matches("photocatalytic art", ["cat", "photo"], "cat photo", exact=False, ignore_case=False)
    assert _matches("a photo of a cat", ["cat", "photo"], "cat photo", exact=False, ignore_case=False)
    assert not _matches("a photo only", ["cat", "photo"], "cat photo", exact=False, ignore_case=False)


def test_exact_match():
    assert _matches("a cat photo here", [], "cat photo", exact=True, ignore_case=False)
    assert not _matches("a photo of a cat", [], "cat photo", exact=True, ignore_case=False)


# --------------------------------------------------------------------------------
# extract_prompts

def test_extract_prompts_from_parameters(tmp_path):
    png = _make_png(tmp_path / "a.png", "a wizard\nNegative prompt: ugly\nSteps: 4, Seed: 1")
    assert extract_prompts(png) == ("a wizard", "ugly")


def test_extract_prompts_from_comfy_graph():
    p = SAMPLES_DIR / "flux2-txt2img.png"
    if not p.exists():
        pytest.skip("sample not present")
    positive, _negative = extract_prompts(p)
    assert "catgirl" in positive.lower()


# --------------------------------------------------------------------------------
# CLI

@pytest.fixture
def corpus(tmp_path):
    _make_png(tmp_path / "captain.png", "a starfleet Captain on the bridge\nNegative prompt: blurry\nSteps: 4")
    _make_png(tmp_path / "wizard.png", "an old wizard\nNegative prompt: lowres, blurry\nSteps: 4")
    (tmp_path / "sub").mkdir()
    _make_png(tmp_path / "sub" / "cat.png", "a photo of a catgirl\nNegative prompt: monochrome\nSteps: 4")
    return tmp_path


def test_search_finds_matches(corpus, capsys):
    rc = cli.main(["search", "wizard", "-d", str(corpus)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "wizard.png" in out
    assert "captain.png" not in out


def test_search_recurses_subdirs(corpus, capsys):
    rc = cli.main(["search", "catgirl", "-d", str(corpus)])
    assert rc == 0
    # chandra emits native OS paths, so build the expected subdir fragment with the platform separator
    # ('sub/cat.png' on POSIX, 'sub\\cat.png' on Windows).
    assert str(Path("sub") / "cat.png") in capsys.readouterr().out


def test_search_fragments_anded(corpus, capsys):
    # "photo cat" matches the catgirl image (both substrings), order-independent.
    assert cli.main(["search", "photo", "cat", "-d", str(corpus)]) == 0
    assert "cat.png" in capsys.readouterr().out


def test_search_smart_case(corpus, capsys):
    # "captain" (lowercase) matches "Captain"; "Captain" (uppercase) is case-sensitive.
    assert cli.main(["search", "captain", "-d", str(corpus)]) == 0
    assert "captain.png" in capsys.readouterr().out
    assert cli.main(["search", "captain", "-d", str(corpus)]) == 0  # control
    # An uppercase fragment not present verbatim should miss:
    assert cli.main(["search", "CAPTAIN", "-d", str(corpus)]) == 1


def test_search_negative_scope(corpus, capsys):
    # "blurry" is only in negatives → -n finds it, -p does not.
    assert cli.main(["search", "blurry", "-n", "-d", str(corpus)]) == 0
    assert cli.main(["search", "blurry", "-p", "-d", str(corpus)]) == 1


def test_search_exact_vs_fragment(corpus, capsys):
    assert cli.main(["search", "--exact", "starfleet Captain", "-d", str(corpus)]) == 0  # contiguous
    capsys.readouterr()
    assert cli.main(["search", "--exact", "Captain starfleet", "-d", str(corpus)]) == 1  # wrong order


def test_search_no_terms_is_usage_error():
    assert cli.main(["search"]) == 2


def test_search_no_match_returns_one(corpus):
    assert cli.main(["search", "dragon", "-d", str(corpus)]) == 1


def test_search_dirs_only(corpus, capsys):
    rc = cli.main(["search", "blurry", "-n", "--dirs-only", "-d", str(corpus)])
    assert rc == 0
    out = capsys.readouterr().out.strip().splitlines()
    # blurry is in captain.png and wizard.png (both in corpus root) -> one deduped directory
    assert out == [str(corpus)]


def test_search_recurses_png_extensions_case_insensitively(tmp_path):
    # The same PNG is accepted by an explicit path and by directory recursion,
    # regardless of how its extension is capitalized.
    nested = tmp_path / "nested"
    nested.mkdir()
    expected = [
        _make_png(tmp_path / "lower.png", "a sample"),
        _make_png(nested / "upper.PNG", "a sample"),
        _make_png(nested / "mixed.PnG", "a sample"),
    ]
    _make_png(nested / "not-a-png.txt", "a sample")
    explicit = subprocess.run(
        [sys.executable, "-m", "chandra.cli", "search", "sample", "-d", str(expected[1])],
        capture_output=True, text=True, check=True,
    )
    assert explicit.stderr == ""
    assert explicit.stdout.splitlines() == [str(expected[1])]
    result = subprocess.run(
        [sys.executable, "-m", "chandra.cli", "search", "sample", "-d", str(tmp_path)],
        capture_output=True, text=True, check=True,
    )
    assert result.stderr == ""
    assert result.stdout.splitlines() == [str(path) for path in sorted(expected)]


def test_search_reads_paths_from_stdin(corpus, capsys, monkeypatch):
    import io
    # Feed an explicit candidate list on stdin (the chaining mechanism); filter it.
    candidates = "\n".join(str(p) for p in sorted(corpus.rglob("*.png")))
    monkeypatch.setattr("sys.stdin", io.StringIO(candidates))
    rc = cli.main(["search", "--stdin", "wizard"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "wizard.png" in out and "captain.png" not in out


def test_search_any_is_or(corpus, capsys):
    # captain.png has "captain", wizard.png has "wizard": --any matches either; default AND matches neither.
    assert cli.main(["search", "--any", "captain", "wizard", "-d", str(corpus)]) == 0
    out = capsys.readouterr().out
    assert "captain.png" in out and "wizard.png" in out
    assert cli.main(["search", "captain", "wizard", "-d", str(corpus)]) == 1  # AND: no single image has both


def test_search_invert_excludes(corpus, capsys):
    # -v wizard: everything except the wizard image.
    assert cli.main(["search", "-v", "wizard", "-d", str(corpus)]) == 0
    out = capsys.readouterr().out
    assert "wizard.png" not in out
    assert "captain.png" in out and "cat.png" in out


def test_search_and_not_via_pipe(corpus, capsys, monkeypatch):
    import io
    # blurry (captain, wizard) THEN NOT wizard -> captain only. (captain AND NOT wizard)
    monkeypatch.setattr("sys.stdin", io.StringIO("\n".join(str(p) for p in sorted(corpus.rglob("*.png")))))
    assert cli.main(["search", "--stdin", "-n", "blurry"]) == 0
    piped = capsys.readouterr().out
    monkeypatch.setattr("sys.stdin", io.StringIO(piped))
    assert cli.main(["search", "--stdin", "-v", "wizard"]) == 0
    final = capsys.readouterr().out
    assert "captain.png" in final and "wizard.png" not in final


def test_search_context_snippet_no_color_off_tty(corpus, capsys):
    # capsys stdout is not a TTY -> snippet shown, but no ANSI color codes.
    assert cli.main(["search", "-C", "captain", "-d", str(corpus)]) == 0
    out = capsys.readouterr().out
    assert "captain.png" in out
    assert "starfleet" in out.lower()   # context around the match is shown
    assert "\x1b[" not in out           # no color escapes when output isn't a terminal


def test_search_pipeline_intersection(corpus, capsys, monkeypatch):
    import io
    # Stage 1: everything with "blurry" in the negative; Stage 2: narrow to those mentioning "wizard".
    all_pngs = sorted(corpus.rglob("*.png"))
    monkeypatch.setattr("sys.stdin", io.StringIO("\n".join(str(p) for p in all_pngs)))
    assert cli.main(["search", "--stdin", "-n", "blurry"]) == 0
    piped = capsys.readouterr().out  # captain.png + wizard.png

    monkeypatch.setattr("sys.stdin", io.StringIO(piped))
    assert cli.main(["search", "--stdin", "wizard"]) == 0
    final = capsys.readouterr().out
    assert "wizard.png" in final and "captain.png" not in final
