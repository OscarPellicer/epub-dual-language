import os

from epub_dual_language.cli import DEFAULT_MODEL, build_parser, load_environment


def test_parser_defaults_match_launch_configuration() -> None:
    args = build_parser().parse_args(["book.epub", "Spanish"])

    assert args.chunking == "tokens"
    assert args.max_tokens == 4000
    assert args.max_concurrency == 0
    assert args.minimum_unit_characters == 0
    assert args.layout == "paragraph"
    assert args.sentences_per_unit == 5
    assert args.translation_style == "italic-muted"
    assert args.translator_notes is True
    assert args.model == DEFAULT_MODEL == "google/gemini-3.7-flash"
    assert args.reasoning_effort == "auto"
    assert args.overwrite is False


def test_parser_accepts_provider_defined_reasoning_label() -> None:
    args = build_parser().parse_args(
        ["book.epub", "Spanish", "--reasoning-effort", "economy-v2"]
    )

    assert args.reasoning_effort == "economy-v2"


def test_parser_accepts_explicit_overwrite() -> None:
    args = build_parser().parse_args(["book.epub", "Spanish", "--overwrite"])

    assert args.overwrite is True


def test_load_environment_reads_dotenv_from_calling_directory(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    tmp_path.joinpath(".env").write_text("OPENROUTER_API_KEY=from-dotenv\n", encoding="utf-8")

    load_environment()

    assert tmp_path.joinpath(".env").exists()
    assert os.environ["OPENROUTER_API_KEY"] == "from-dotenv"


def test_load_environment_keeps_existing_environment_value(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENROUTER_API_KEY", "from-shell")
    tmp_path.joinpath(".env").write_text("OPENROUTER_API_KEY=from-dotenv\n", encoding="utf-8")

    load_environment()

    assert os.environ["OPENROUTER_API_KEY"] == "from-shell"
